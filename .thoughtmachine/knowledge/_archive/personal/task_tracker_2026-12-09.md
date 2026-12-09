## Current Status (2026-10-29)
**Current as of 2026-11-02, Gen 56.** (Heading above retained for section addressing.)

- **W6: CLOSED.** PR `#277` (`feat(w6): Stop=Detach & FIFO Queue`) squash-merged; design revision `#276` landed first. `dev` == `6c2061f7`. Old worktree `.worktrees/w6-worker` removed.
- **W7: IN PROGRESS.** Worktree `.worktrees/w7-isolation`, branch `w7/isolation`, cut from `dev` at `6c2061f7`. Scope approved by Main:
  - **A — Process isolation (core).** Workers must leave the API server's threads; `CancellationToken` must function across a true process boundary. Design must choose and justify the mechanism (`multiprocessing` vs separate services) and define the IPC/socket contract for the API server ↔ worker process boundary.
  - **B — Container hardening.** `pids_limit` in container config; fork bomb dies in-container.
  - **C — Ungated host write (P1).** Visual tool writes `artifacts/visual/*.png` straight to the host. Ruling: route it through the **same** gate as any other host write. Do not invent a new mechanism.
- **First deliverable of W7 is a design doc**, not code: `docs/design-process-isolation.md`, every claim cited `path:LINE`.
- **Gate at W6 close:** 5950 passed / 69 skipped / 5 xfailed / 0 failed across the whole tree (8 foreground chunks — one process cannot finish behind the dispatch wall).
- **Next task on record after W7 A/B/C:** the hygiene ticket set filed from W6 reconnaissance (see the "NOT YET FILED" block below) plus the `cpu_quota` hardcode in `infra/container_manager.py:814`.


## Recent operational state (2026-10-29)

- Gen 54 closing rulings: archive:L2050 (macOS advisory; KB 7-file set published;
  force-push 7308597e; approved and pushed; two tickets to be FILED; next task).
- Code complete: D3 at 16e79d68 — archive:L2042. W2 credential ruled spec —
  archive:L2019. CI-red fix 28b3576c — archive:L2009.

## Active Tasks

| Task | State | Archive |
|---|---|---|
| `bug/reasoning-block-pop-in` on `fix/reasoning-ui-streaming` | next task, not started | archive:L2050 |

## Open Items (unresolved)

| Item | What is open | Archive |
|---|---|---|
| Flaky `test_new_session_without_workspace_id_cannot_rescope` | `### OPEN BUG`; root-caused 2026-10-21 as a broken detector, never marked closed in the old file | archive:L1799 |
| `bug/ci-workspace-ceiling-inert` | ticket still to be filed | archive:L2019 |
| Two tickets from Gen 54 rulings | idle-stop ack honesty; WS-frame diagnostic | archive:L2050 |
| Report-only follow-ups | follow-ups noted, none actionable yet | archive:L1705 |
| OPEN DECISIONS Q1 to Q3 | awaiting rulings | archive:L1759 |
| `hygiene/manifest-yaml-invalid` | `manifest.yaml` does not parse as YAML - two pre-existing defects (`cold:` block mixes sequence and mapping keys; unquoted `: ` in a `scope_notes` scalar) | this session |

Related lesson for the flaky test: broken detector, not broken product —
see the durable-rules table in `personal/lessons_learned.md`.

## 2026-10-29 — 2026-10-29 — `hygiene/manifest-yaml-invalid`: **syntax half ...

2026-10-29 — `hygiene/manifest-yaml-invalid`: **syntax half CLOSED, data half stays filed.**

`manifest.yaml` now parses strictly: whole-document `yaml.safe_load` is clean (was `ParserError` at L279), 15 top-level keys, per-block parse 15/15 (was 13/15), 371 → 373 lines, 15,165 → 15,239 B. Both fixes were syntax-only, per the operator ruling that a syntax fix must not become a data-routing decision:

- `cold:` (L250) restructured from a block sequence into a mapping `{totals, integrity_warning, entries}`, the 7 archives moved under `entries:`. Restructured rather than re-indented because `totals.files: 7` counts the whole list — indenting it under the last entry would have silently re-scoped it.
- `scope_notes.policy_status` (L333) converted to a `>-` folded scalar, the same idiom `integrity_warning` already uses, killing the unquoted `: `.

No path value changed (36 `path:` values, identical multisets). **Still open, untouched by ruling:** 5 of 7 `cold:` and 5 of 6 `stubs:` paths say `personal/` while the files live in `archive/`; `personal/tool_categories.md` resolves nowhere (file is at `knowledge/tool_categories.md`); 7 of the 17 files in `archive/` are declared nowhere.

No commit was possible or needed: no code opens this file (its own header says so; a repo-wide search found zero openers) and it is git-ignored via `.gitignore:220`, so a fresh clone has no `manifest.yaml` at all — a future loader would silently no-op.

Residual caveat, recorded rather than papered over: no pre-edit byte snapshot was taken, so "the edit touched only those two regions" is proven *relatively* (13 of 15 blocks byte-identical to the reconstruction) and not against the original bytes. Lesson filed: `personal/lessons_learned.md`, "Editing an untracked file: snapshot the bytes, not the description".

## Ticket ledger (as filed / parked)

| Ticket | State | Archive |
|---|---|---|
| `ci/promote-web-ui-tests-to-testpaths` | filed | archive:L1526 |
| `bug/worker-stats-missing-fields` | filed | archive:L1548 |
| `hygiene/conftest-guard-duplication` | filed | archive:L1562 |
| `bug/legacy-record-read-500s` | filed | archive:L1576 |
| `bug/core-messages-not-truthful-to-user` | filed | archive:L1414 |
| `hygiene/gh-run-list-full-id` | parked | archive:L1430 |
| `hygiene/retire-p2-read-fallback` | parked | archive:L1434 |
| `hygiene/sys-modules-purge-without-restore-ecosystem` | parked | archive:L1467 |

## Superseded — do NOT re-apply

| Superseded thing | Superseded by | Archive |
|---|---|---|
| `HELD PENDING OPERATOR RULING — apply_config re-scope gate` | `RULING 1 SHIPPED` (option B NARROWED, a4c3296f + 51a87058). Do NOT re-apply the held gate. | archive:L1799 and archive:L1933 |
| Hook-TRUTH finding of 09-21 item 3 | Hook-TRUTH correction | archive:L1954 |
| Earlier ref map | REF MAP CORRECTION | archive:L2046 |

## Where the work log lives (date to archive lines)

| Heading dates | Archive lines |
|---|---|
| undated head: status, digests, Archived, Recent Work Log | L7 to L656 |
| 2026-08-20 to 2026-08-31 | L36 to L434 |
| 2026-09-01 to 2026-09-12 | L430 to L1173 |
| 2026-09-17 to 2026-09-30 | L1177 to L1404 |
| 2026-10-04 to 2026-10-11 | L1415 to L1599 |
| 2026-10-12 to 2026-10-21 | L1607 to L2010 |
| 2026-10-23 to 2026-10-29 | L2020 to L2051 |

## How to search the archive

```bash
cd .thoughtmachine/knowledge/personal
B=task_tracker_archive_2026-10-29.md
grep -c "^## " $B                 # expect 298
grep -n "^## 2026-10-2" $B        # late-October turns
grep -n -i "OPERATOR RULING\|RULING\|SUPERSED" $B
sed -n "2040,2060p" $B            # Gen 54 closing rulings
```

Read 1 to 3 entries per turn. Do not load the archive whole.

## Completed

Pointer rows only — detail lives in the archive.

| Work | Outcome | Archive |
|---|---|---|
| Wave 5 (D) class-aware TTL | delivered, a381ebc5 | archive:L1705 |
| Gen 47 sequence gate | gate defined and applied | archive:L1795 |
| Job 2 container lifecycle | delivered | archive:L1471 |
| D3 | code complete, 16e79d68 | archive:L2042 |
| CI-red fix | 28b3576c | archive:L2009 |
| Operator-filed hygiene strands | triaged into the ticket ledger above | archive:L1479 |

## Restructure log

- 2026-10-29: `task_tracker.md` (2,055 lines) renamed to
  `task_tracker_archive_2026-10-29.md`, 4-line header prepended, index rebuilt
  from the heading map. Content below the header is byte-identical. Prior
  archive: `archive/archive_tasks_c.md` (2026-09-28). Known defect: 24 headings
  carry a duplicated `## ` prefix; 3 `^# ` lines exist (L1 notice, L5 real H1,
  L1615 brief heading).
- 2026-10-29: `manifest.yaml` token fields for `lessons_learned` and
  `task_tracker` brought back in line with reality: `budget_tokens` 3000/2500,
  `measured_tokens` re-measured as `bytes / 4` (the KB tool convention) =
  1658/1371, `over_budget` set to false. Two pre-existing YAML syntax defects
  found (`cold:` block mixes sequence and mapping keys; unquoted `: ` in a
  `scope_notes` scalar); deliberately left to `hygiene/manifest-yaml-invalid`.

## 2026-10-29 — ## Gen 54 → Delivery Arc: onboarding brief for the incoming ...

## Gen 54 → Delivery Arc: onboarding brief for the incoming Main engineer

**Status: OPERATOR-PROVIDED, NOT INDEPENDENTLY VERIFIED.** Recorded verbatim in substance as supplied. CI status, merge state and test counts could not be checked from this workspace (`ci` and `network` are `banned`); the branch-hash claims below *were* verified with git and are annotated.

State of the machine, as briefed:
- `dev` green; Core Stabilization Sprint closed; async engine stable, streaming, concurrent.
- Ghosts cleared: structured refusal fix (`success: False`), Vault schema (`root`/`git_identity`), D3 workspace creation — all actually merged. Gen 53 claimed completion; Gen 54 verified on disk and fixed what was missing.
- Structural seams healed: asymmetric credential derivation unified (killing phantom provider restarts), local-first container probing (fail-closed on missing images), UI Event Bus fixed by binding tool calls to `tool_call_id` (no duplicated/mismatched tool bubbles), pre-first-token streaming timeout retries with partial-text persistence.
- CI gated: frontend `vitest` suite is now a blocking gate (681 tests); the "advisory" loophole is closed.

Current focus — Delivery Arc:
- Design Pass complete for **Sysprompt Addendum** (first-class session memory surviving pruning) and **Context Injection** (Tier 1 mid-stream drain): `docs/design-sysprompt-addendum-and-injection.md`, branch `docs/sysprompt-addendum-design`.
- Toward V3: Agent's Mental Model (Workspace Image = runtime, Host Bash = bootstrapping), Credential Delivery (so the agent can push PRs), the Tima rename.

Working agreements to inherit:
- *Read beats ruling:* the code is the territory.
- *Scope of the read ≠ scope of the claim:* an agent cannot see outside its workspace, so "it doesn't exist" means "not visible from here."
- *Verified at a moving head:* branches move fast; verify the actual commit hash before asserting a fix is merged. (This bit during Gen 54 — see branch-hash note below.)

Verified branch state at handoff (git, local vs `origin`, 2026-10-18 session):
- `dev` = `adfb5ef6` locally and on origin.
- `fix/reasoning-ui-streaming` local = `96dbc3a5` = origin. NOTE: the fix commit is `7c5f1fae`; `96dbc3a5` sits on top and files two tickets (container-stop ack honesty, WebSocket frame diagnostics). PR body should mention it or the commit should move.
- `docs/gen-54-kb-housekeeping` = `5bf84e91` = origin.
- `docs/sysprompt-addendum-design` = `8a2e9e38` local (§13 rulings), origin still at `bc02333e` — needs one more push.

Open before implementation can start: D-1 (own session field vs `metadata`), D-3 (pace of narrowing `[SYSTEM NOTIFICATION]`), D-7 (budget enforcement: refuse vs evict-and-report), plus §5.5's unverified frontend default arm (one `grep`). Tickets T-1..T-6 split off in §13.4.

## 2026-11-01 — ## Hygiene tickets to file (from W6 design reconnaissance, G...

## Hygiene tickets to file (from W6 design reconnaissance, Gen 56) — NOT YET FILED
Discovered while revising `docs/design-worker-lifecycle.md`. Operator (Gen 56) instructed: "File those as separate hygiene tickets later." Recording so they survive the session boundary.

1. **No Dockerfile exists anywhere in the repo.** Only `DockerfileEditor.jsx` (a UI component) was found. Meanwhile every entry in `agent/config/resource_catalog.json` has `container_image: null` and points at `docker/resource/*.Dockerfile` paths that do not exist. Either the catalog is aspirational, or those images are built out-of-band on the host. Blocks any work that needs a browser base image (Ruling 3 / visual tool) — the image must also sit inside `ADMISSION_IMAGE_ALLOWLIST` (`agent/config/defaults.py:159`).
2. **Vision has no substrate.** `ImageBlock` is modelled in the IR but has no producer and no provider adapter, and `ToolResultBlock.content` is typed `str` (`agent/core/ir.py:80`). Any screenshot/visual tool needs an IR change plus two provider adapters before an image can reach a multimodal model.
3. **Catalog/indexing friction (minor):** `agent/config/resource_catalog.json` entries reference non-existent paths (see 1) — worth a validation test that every referenced path exists.
4. **Adding a permission grain is a 5-place change:** `security/resource_catalog.py:113` (`RESOURCE_CATALOG`) and `:146` (`GRANT_LEVEL_RANKS`), `agent/config/resource_catalog.json`, `defaults.py` `DEFAULT_SESSION_PERMISSIONS`, the workspace-ceiling vocabulary, and the frontend `permissionVocab` test. Not a bug, but undocumented — worth a note in the resource-catalog docs.
5. **Unverified leftover:** the original W6 doc named `WorkerManagementPanel.jsx`; the revision worker could not confirm it exists and recorded it as "not re-verified" rather than asserting absence. Confirm or delete on next pass.

## 2026-11-01 — W6 design revision CLOSED (branch `docs/w6-design-revise`, 3...

W6 design revision CLOSED (branch `docs/w6-design-revise`, 3 commits, awaiting operator push).
- 6fd3b3cc revise per three operator rulings (+491/-150) -> 802 lines
- fc700d0b rule on detached queries, amend Q4 (+103/-4) -> 901 lines
- 15938646 close fifteen semantic-review findings (+99/-31) -> 969 lines
Verified: commit-stat arithmetic (901+99-31=969), root `/workspace` status CLEAN, `blame` on L769 confirms the in-place heading fix landed.
OPEN ITEMS carried into W6 implementation (do NOT lose these):
1. [NEEDS MAIN RULING] browser image: create a dedicated `browser` resource image or extend `RESOURCE_IMAGE_TAG`? There is no Dockerfile in the repo and `ADMISSION_IMAGE_ALLOWLIST = (DEFAULT_IMAGE, RESOURCE_IMAGE_TAG)` (`agent/config/defaults.py:159`). The doc is marked, not guessed.
2. v1 `visual` tool renders `file:///workspace/...` only - an `http(s)://` path needs a CITED network level; `write`/`outbound` was NOT FOUND and the claim was withdrawn.
3. Implementation must add `RENDER_TIMEOUT_SECONDS = 30` (`agent/config/defaults.py`, next to `WORKER_TIMEOUT_SECONDS` :61) and `IMAGE_CAP_BYTES = 1_000_000`.
4. `cleanup_stale_worker_containers` (`infra/container_manager.py:5104`) MUST be modified to skip `detached` workers - it reclaims containers and would destroy exactly what detach preserves.
5. `_action_reset` must call `_action_kill`, NOT the repointed `_action_stop`; `command.json {"action":"stop"}` inherits detach semantics (kill not exposed there in v1).
6. `_call_with_deadline(..., on_timeout="kill", container=None)` needs the handle; ValueError without it.
Hygiene tickets still to file (from Gen 56 ruling iii): unchanged, see earlier entries.

## 2026-11-01 — W6 design doc FINAL before merge: branch `docs/w6-design-rev...

W6 design doc FINAL before merge: branch `docs/w6-design-revise`, branch tip `0acf77a9`, file 1032 lines, worktree clean. Line chain: 802 -> 901 (fc700d0b) -> 969 (15938646) -> 1032 (0acf77a9, +72/-9). PR 276.
Commit 4 wrote in Main's four rulings: (i) resume operator-initiated v1, no auto-resume, panel shows queue count + job IDs, parent has no resume API; (ii) TTL rejection must surface on runtime channel + audit log (identifiers NOT FOUND -> pin by citation at implementation); (iii) visual is the ONLY exception in v1, second long-blocking tool needs its own ruling; (iv) dedicated executor image `VISUAL_RENDER_IMAGE`, not RESOURCE_IMAGE_TAG, pinned by digest, allow-list of exactly one, network banned, provisioning-path parameterisation is a W6 sub-task. `[NEEDS MAIN RULING]` retired.
TWO FIXES I made on my own judgement (operator told to be told): (a) chained-query bullet said a submission resumes a detached worker -> contradicted ruling (i); rewritten so the mechanical ordering is what a RESUME does; (b) Q5 `target` param still advertised `http(s)://` -> contradicted ruling (iv); now file:// only, http(s) rejected with actionable error.
Brief-review gaps I flagged for the W6 implementation brief: premise re-verification must script ~28 cited path:LINE symbols; brief omits (1) `cleanup_stale_worker_containers` skip-detached change + test, (2) `_action_reset -> _action_kill` + test that reset still drops context, (3) `command.json` inherits detach + new `POST .../kill` route, (4) the worker-panel resume surface is a FRONTEND change (vitest needs TMPDIR=/tmp) , (5) runtime-channel/audit-log + provisioning-parameterisation are DISCOVERY tasks with unverified identifiers, (6) `_call_with_deadline` unit tests for both on_timeout modes, (7) http(s) rejection test, (8) the "~61 hard-coded literals / ~20 test files" figure in the brief is unverified -- re-derive before trusting the 4x ripple estimate.

## 2026-11-01 — W6 2.1a (Stop=Detach, core) — IN PROGRESS on branch `w6/impl...

W6 2.1a (Stop=Detach, core) — IN PROGRESS on branch `w6/implementation` in `.worktrees/w6-worker`.

*** BLOCKING FACT DISCOVERED THIS GEN *** The W6 design doc on `dev` is the 969-line pre-amendment version. The 1032-line amended revision (four operator rulings: operator-initiated resume, TTL-expiry surfacing on channel+audit, visual-is-the-only-exception, VISUAL_RENDER_IMAGE) was committed as `0acf77a9` but NEVER PUSHED, and the PR 276 squash merge at `e424a745` dropped it. `0acf77a9` is alive in the local repo's reflog only; I secured it as branch `docs/w6-rulings-final`. It needs to be pushed and merged as its own PR before the implementation PR lands, otherwise dev keeps the obsolete doc (still carrying `[NEEDS MAIN RULING]` at :865-866 and a submission-resumes-a-worker bullet that contradicts ruling 1). Line count verified by hunk arithmetic: +63 net over 969 = 1032.

COMMITS SO FAR on `w6/implementation` (base `e424a745`):
```
089adb6c chore(w6): add citation verifier script          +207
4d032ad2 feat: Stop detaches, terminate splits out as kill +264/-56
c533d799 stop-gap: regression call sites must KILL          +25/-8
0ff63317 detached workers exempt from stale-container sweep +166/-1
468b60e0 detached-worker TTL in PeriodicStaleCheck         +163/-9
64fbe85f Session Stop cascade terminates (kill)             +69/-43
2496c91e REST stop->detach, new sibling kill route         +102/-32
36136daa cross-process kill command + 2.1b seam marker      +18/-3
15e6936d test: kill-vs-detach vocabulary (6 suites)         +63/-41
1b32f22e, 2cf81746, 37b5939d, ed759956  test: force/cap doubles model both verbs
67226047 test: instance_ui retarget to /kill + detach half   +82/-8
```
Broad worker/bridge sweep: **488 passed, 2 skipped, 0 failed**.

PHASE 1 DISCOVERY ANSWERS (settled, do not re-investigate):
- Runtime channel = `_publish_global_worker_event` (`tools/workspace/worker_thread.py:305`) -> `EventBus.publish` (`agent/events.py:486`) -> WS broadcast (`web_ui/backend/event_forwarder.py:84`).
- Audit log = `thoughtmachine/audit_logger.py:125 audit_event` (rotating, `CONTAINER_AUDIT_LOG_PATH`, never raises). NOT `agent/config/audit.py`.
- `VISUAL_RENDER_IMAGE` parameterisation = **NO**. Four hard proofs: literal `ADMISSION_IMAGE_ALLOWLIST = (DEFAULT_IMAGE, RESOURCE_IMAGE_TAG)` (`agent/config/defaults.py:159`); admission Deny on any non-allowlisted repo name (`security/admission_gate.py:432-440`); single vault Dockerfile with "no `dockerfile_path` override" (`infra/container_manager.py:4246-4250`, `infra/containers/executor.py:1291`); zero `*_IMAGE` env vars and zero image digests repo-wide. Approved sub-task, DEFERRED, no fallback to `RESOURCE_IMAGE_TAG`.

REMAINING WORK:
1. Push `docs/w6-rulings-final` + merge (operator or host).
2. Re-cut `w6/implementation` from the merged doc tip (or accept doc/impl landing together).
3. Phase 2.1b — FIFO queue, single-in-flight, inert-until-resume, queue rejection at TTL. ONE seam marker exists at `_action_query`; `_action_query` currently still implicitly resumes a detached worker (2.1a stop-gap) and MUST become enqueue-only; drop the "resume (or a query) revives it" phrase from `detach()`'s docstring.
4. Deferred coverage: T1 (reset => `context.json` gone from disk + no detached thread left), dedicated `/kill` route tests (200/404/terminates-not-parks), cross-process `command.json` kill-vs-stop, detach->resume round trip.
5. Frontend: `WorkerManagementPanel.jsx` still sets `runtime_status: 'stopped'` optimistically, no `detached`/`killed` vocabulary, no Kill button, and no queue-count/job-ID/Resume surface (ruling 1).
6. Phase 2.3 visual grain + 2.4 visual tool (blocked on sub-task 3 above).

WORKER OPERATION NOTES: default worker, `force=True`, purpose=coding, style=precise. It burns ~650-830s and 55-80k tokens per dispatch and soft-times-out at 900s; scope each dispatch to ONE code area and tell it to commit per file (it CAN commit). It did not lose work, but two passes ended uncommitted and I banked them: always `git_read status` in the worktree after every dispatch and commit path-scoped immediately.

## 2026-11-01 — ## Gen 56 — W6 2.1a branch RE-CUT DISASTER, recovered. Curre...

## Gen 56 — W6 2.1a branch RE-CUT DISASTER, recovered. Current git state.

- `dev` = `origin/dev` = `e424a745` (**unchanged — the doc merge did NOT land**).
- `docs/w6-rulings-final` = `0acf77a9` (1032-line amended doc), **pushed**, `refs/remotes/origin/docs/w6-rulings-final` = `0acf77a9`. No PR exists for it, so `gh pr merge` failed.
- `w6/implementation` = `e424a745` — **EMPTY, wiped by `git branch -D` + re-cut**. Superseded; ignore it.
- **`w6/impl-2.1a` = `67226047` — THE REAL BRANCH.** Contains all 14 commits (089adb6c, 4d032ad2, c533d799, 0ff63317, 468b60e0, 64fbe85f, 2496c91e, 36136daa, 15e6936d, 1b32f22e, 2cf81746, 37b5939d, ed759956, 67226047) on top of `e424a745`. Created by me from the recorded tip SHA after the branch was destroyed. Verified: `merge_base e424a745 67226047 --is-ancestor` = true.
- `.worktrees/w6-worker` checked out on `w6/impl-2.1a`, tree clean.
- **PENDING from operator:** merge the doc into the impl branch so 2.1b is built against the 1032-line spec:
  `git -C .worktrees/w6-worker merge docs/w6-rulings-final` (doc-only, conflict-free).
- **Operator answers received (Gen 56):** credentials/W7 = next wave after W6; "malicious other tab" = closed in W4 Auth Boundary (Host-header validation vs DNS rebinding, `HttpOnly; SameSite=Strict`, ASGI middleware on every route). Both are SETTLED — do not re-litigate.
- **Operator directive for 2.3:** add the `visual: [banned, ask, view]` grain to `RESOURCE_CATALOG` NOW, but the visual tool must **fail closed** (refuse to execute) until sub-task 3 (dedicated `VISUAL_RENDER_IMAGE`) exists. Grain is inert until 2.4. Lock permission structure + tests first.
- Next up after doc merge: **2.1b FIFO queue** (operator confirmed: build against the merged 1032-line doc).

## 2026-11-01 — W6 sub-task 2.1b COMPLETE on `w6/impl-2.1a` (worktree `/work...

W6 sub-task 2.1b COMPLETE on `w6/impl-2.1a` (worktree `/workspace/.worktrees/w6-worker`, tree clean, HEAD `53ab83e9`).
Commits this stretch: `7d1ab0c6` doc pin (TTL-rejection runtime-channel + audit citations), `0b2bd1bc`+`bac369cb` all-or-nothing queued-query acceptance + tests, `fc39a0f7`+`53ab83e9` same contract on `submit_query` + tests. Earlier: `b1f072dc`, `2048d53d`, `4ab9da4b`.
Acceptance gate passed: 11-file worker baseline **503 passed / 2 skipped / 12 subtests**, zero pre-existing failures. Delta independently confirmed by deselecting the 4 new tests (503 vs 499).

Remaining W6 work, in order:
1. **Frontend wire-up** — `WorkerManagementPanel.jsx`: still hardcodes `runtime_status:'stopped'`, no `detached`/`killed` vocabulary, no Kill button, no queue-count / job-ID / Resume surface. Needs `web_ui/backend/workspace_routes.py::_worker_active_entry` to expose queue count + job IDs (ruling 1) first. vitest needs `TMPDIR=/tmp`.
2. **W6 2.3** — add `visual: [banned, ask, view]` to `RESOURCE_CATALOG` now, but the tool **fails closed** until sub-task 3 (`VISUAL_RENDER_IMAGE`) exists. Grain inert until 2.4; lock permission structure + tests first. `VISUAL_RENDER_IMAGE` = dedicated digest-pinned image, allow-list of one, network banned, no fallback to `RESOURCE_IMAGE_TAG`.
3. **Deferred coverage** — T1 (`reset` ⇒ `context.json` gone AND no detached thread), `/kill` route 200/404, cross-process `command.json` kill-vs-stop, detach→resume round trip.
4. **Blocked on operator:** no push (network `banned`). Preferred single PR from `w6/impl-2.1a` carrying doc + code. `docs/w6-rulings-final` (`0acf77a9`) is pushed but has no PR; `w6/implementation` is a dead empty ref at `e424a745` — ignore.

## 2026-11-01 — **OPERATOR DIRECTIVE — VISUAL TOOL SECURITY INVARIANTS (mand...

**OPERATOR DIRECTIVE — VISUAL TOOL SECURITY INVARIANTS (mandatory for W6 2.3/2.4).** An external security review landed; `VISUAL_RENDER_IMAGE` is the proving ground for these invariants and MUST enforce all of them:
1. **No Docker socket** — `/var/run/docker.sock` must never be mounted.
2. **No network** — `network: banned`.
3. **Drop all capabilities** — `--cap-drop=ALL`.
4. **Non-root** — container runs as a non-root user.
5. **Strict limits** — hard CPU, memory (512 MB), and PID limits.
6. **Ephemeral** — destroyed in a `finally` block on timeout / cancel / success.
Tests must assert these container configurations directly if the Docker SDK allows introspection, or at minimum assert the parameters passed to container creation. Still no fallback to `RESOURCE_IMAGE_TAG`; dedicated digest-pinned image, allow-list of one.

**Operator-approved sequence (Gen 56):** (1) backend wire-up — expose queue count + job IDs in `web_ui/backend/workspace_routes.py::_worker_active_entry`, in two dispatches (backend first, then frontend panel); (2) W6 2.3 visual grain + visual tool; (3) deferred coverage (T1 reset test, `/kill` 200/404, cross-process `command.json` kill-vs-stop, detach→resume round trip).
**PR:** operator pushed `w6/impl-2.1a` and opened the PR against `dev` from the host (agent has no network).

## 2026-11-01 — **W6 2.2 backend wire-up DONE** on `w6/impl-2.1a` (worktree ...

**W6 2.2 backend wire-up DONE** on `w6/impl-2.1a` (worktree `/workspace/.worktrees/w6-worker`, tree clean, HEAD `3dd4cbba`). Commits: `e291675f` feat(api) queue surface, `e0573107` tests, `3dd4cbba` key-set widening.
`GET /api/workspace/{ws_id}/workers/active` (and the workspace overview, which shares `_collect_active_workers`) now carries `queued_query_count` + `queued_query_ids` (FIFO) per worker entry, from `WorkerThread.pending_query_jobs()`. Additive only — no field renamed or retyped. New helper `_worker_queued_queries(thread)` in `web_ui/backend/workspace_routes.py`.
Degradation contract: missing `pending_query_jobs` ⇒ silent 0/[] (genuinely no queue); getter raises or returns non-sequence ⇒ `logger.warning` (exc_info on the raise path) then 0/[] — payload shape unchanged, visibility via log. 4 new tests + 2 widened key-set assertions; `test_active_workers.py`+`test_worker_crud.py` = 14 passed, broader 5-suite run = 35 passed.

**NEXT: frontend dispatch** — `WorkerManagementPanel.jsx`: still hardcodes `runtime_status:'stopped'`, no `detached`/`killed` vocabulary, no Kill button, no queue-count / job-ID / Resume surface. Backend is ready to consume. vitest needs `TMPDIR=/tmp`. Panel whitelists the keys it reads, so the new fields are inert until wired.
Then: W6 2.3 visual grain + visual tool (see the security-invariants entry above — no docker.sock, network banned, cap-drop=ALL, non-root, 512MB/CPU/PID limits, destroyed in `finally`), then deferred coverage.
**Blocked on operator:** no network here; `origin/w6/impl-2.1a` currently at `53ab83e9`, so commits `e291675f`/`e0573107`/`3dd4cbba` are NOT yet pushed — operator needs to `git push` from the host.

## 2026-11-02 — W6 frontend panel COMMITTED (branch w6/impl-2.1a, worktree ....

W6 frontend panel COMMITTED (branch w6/impl-2.1a, worktree .worktrees/w6-worker): 9690d29f (WorkerManagementPanel.jsx — detach/kill split, Queue column, visible degradation for unknown statuses) → bea198a9 (ActiveInstances test: `stopped`→`Detached`, SEMANTIC edit, backend emits `detached` at worker_thread.py:1494) → c7e78041 (new WorkerManagementPanelQueueAndTermination.test.jsx, 9 tests). Vitest 3 files / 31 passed. Tree clean.
Gotcha: resume does NOT drain the queue — it re-appends queued items in original FIFO order (worker_thread.py:2727-2742) and continues dequeuing (:2747-2760); ONLY kill rejects the queue (:1530-1533). Any UI/docs copy claiming resume discards queued work is wrong.
Open decision for operator: `disabled={queuedCount===0}` on detached-row Resume means a detached worker with an empty queue can NEVER be resumed from the panel — only Kill or TTL expiry remain. Per operator instruction, but it makes a detached worker unrevivable for new work.
Open ruling conflict: ruling 1 says "no agent resume API", but Worker tool exposes stop/kill/pause/resume (worker_thread.py:3791 VALID_ACTIONS, dispatch :3849/:3855, _action_kill :5693). Agent can bypass the HTTP routes in-process.

## 2026-11-02 — W7 (branch w7/isolation) — 2026 gen 56. Design done (00a1f09...

W7 (branch w7/isolation) — 2026 gen 56. Design done (00a1f091). Implementation NOT started.

NEXT TASK, in phase order from docs/design-process-isolation.md §10.1:
- [ ] P0 — Item C (P1 priority, one file, ship-first): `tools/visual_tool.py` — add `"filesystem:write"` to `required_categories` at :295 and call `check_atomic_operation` immediately before the write at :501; refusal returns via `_fail` (:351) with the FileEditor message shape, ask⇒denied. Tests: refusal envelope, allowed path unchanged.
- [ ] P1 — Item B `pids_limit`: constant in agent/config/defaults.py beside :241/:242; field in ContainerCreateSpec (container_create.py:286-287) AND ContainerSpec (container_registry.py:147-148) in parity; pass at seam container_create.py:439-441; add to allowlist container_registry.py:502 and drift tuple container_manager.py:702-703 (else drift detection silently skips it); fix container_manager.py:814 literal→DEFAULT_CPU_QUOTA; structural parity test walking all 5 hand-set create sites.
- [ ] P2 — command.json instance/id fence (worker_thread.py:4787 / cleanup :4786-4790). HARD GATE for P3: a second reader is unsafe until this lands. Fence = session_id+worker_name+instance_id+epoch; mismatch ⇒ ignore+rename, never delete.
- [ ] P3 — WorkerRuntime extraction behind the socketpair (§5). Then P4 event pump+registry shim, P5 death detection/reconcile, P6 retire fast-paths.

OPERATOR ACTIONS PENDING: push branch w7/isolation (commits 6c2061f7..00a1f091); decide the two callables flagged in §10.3 (prompt-cancellation shape as a control-frame variant; lossy-vs-structural event classification needs agent.events.EventType enumerated).

TEST DISCIPLINE for these phases: never single-file pytest (session/history_provider.py:15 puts main-repo security/*/agent/* first ⇒ false greens). Repo-wide gate needs ~8 foreground chunks of ≤700 tests. Item C touches security gate import paths — a scoped green is NOT evidence; run the security + tools chunks.

## 2026-11-02 — W7 wave (post-pivot, in-process only) — Sleep tool DONE as `...

W7 wave (post-pivot, in-process only) — Sleep tool DONE as `9c77577c` (NOT pushed; operator pushes).

OPERATOR BRIEF CAME WITH FALSE PREMISES — recon refuted 4 of 5:
- `WorkerJobRegistry` exists (`tools/workspace/job_registry.py:53`) but is in-memory + evicts (`:266-270`); no durable job store exists (NONE).
- **`Join` already exists** as a `Worker` tool action: `worker_thread.py:3890 VALID_ACTIONS` + `:5428 _action_join` (polls registry, 0.25s slices, cap 300). It was never missing.
- `Sleep` genuinely did NOT exist → built from zero.
- **`Stop` = graceful detach is ALREADY SHIPPED** (`:1473 def stop` → `:1479 self.detach()`; status `:1495 "detaching"` → `:1515 "detached"`).
- **`_stop_event` is a KILL LATCH, never cleared**, set only in `kill()` `:1554`; `:1640` uses it as the "resume refuses killed" guard. Operator's item 3 ("clear stop_event every turn") would have made killed workers resumable — REFUSED as written, replaced with the correct object (below).

WHAT SHIPPED (`9c77577c`): third distinct signal `_turn_cancel` on `WorkerThread` — per-worker, per-turn. Cleared once per query at top of `_run_tool_loop`; set by `detach()` and `kill()`; bound to the executing thread via `tools.sleep_tool.bind_turn_cancel` (threading.local). Three signals now explicitly separated in code comments: `_stop_event` kill latch / `_pause_event` park flag / `_turn_cancel` in-flight. New `sleep` tool: 300s hard cap REFUSED not clamped, 0.1s slices via `Event.wait`. Gate: 299 passed (sleep+tools+registry, detach/kill/lifecycle/operation-semantics, integration/state_transitions), 1 pre-existing skip.

CAUGHT IN REVIEW: the first cut of the interrupt was a **process-global** Event fanned out from `kill()`. `WorkerManager` holds many workers per process and kill() fires from the monitor thread, so one worker's kill aborted another's sleep. Fixed to thread-scoped; `test_cancelling_one_worker_does_not_cancel_another_worker_sleep` pins it. Lesson: any cancellation primitive for the future process lift must be owner-scoped from day one.

STILL OPEN: Pause removal (340 non-test + 118 frontend + 320 py-test hits; `detach()` reuses `_pause_event` and the W6 park loops `:2744`/`:3022` ARE the Stop park ⇒ must delete Pause as a *user verb* only, keeping the primitive). Needs operator ack on blast radius. Item C visual gate + pids_limit not started.

## 2026-11-02 — ## 2026-11-02 — W7 Item C (visual host-write gate) DONE — co...

## 2026-11-02 — W7 Item C (visual host-write gate) DONE — commit `4e18301a` on `w7/isolation`

Item C shipped. Two surfaces, both needed:
1. `tools/visual_tool.py` `required_categories` now `["visual:view", "container:true", "filesystem:write"]` — outer gate refuses before any container work, so a read-only session costs nothing.
2. Atomic re-check `check_atomic_operation("filesystem:write", self.effective_permissions or {}, "VisualTool", ...)` inside `execute()`, placed at the top of step 4 — i.e. **before** `host_dir.mkdir()` and before container creation, so one check covers both host-side mutations. Wrapped in try/except: a raising gate is a denial. Refusal via the existing `_fail` envelope ("requires filesystem:write (effective filesystem grant: 'read'). No container was created."). `ask` ⇒ refused, no prompt.

VERIFIED FACTS (independent verification dispatch, not worker self-report):
- `ToolBase.effective_permissions` is a real pydantic field, `tools/base.py:56-60`, default `None`. Assigned by `agent/core/tool_executor.py:569-575` (`tool_args['effective_permissions'] = effective`, `{}` in the degraded branch). `get_effective_permissions` always emits `filesystem` (`security/security_gate.py:899-906`), so the gate does NOT silently deny real turns. Only degenerate path: `GATE_AVAILABLE` False ⇒ `{}` ⇒ now denies where it previously ran ungated (intended fail-closed change).
- `check_atomic_operation` (`security/security_gate.py:1386-1420`): `allowed = effective_permissions.get(category)`; `None` ⇒ False (unknown category warning); `_value_satisfies` returns `"ASK"` ⇒ False; else `bool(result)`. Never raises on a dict, raises AttributeError on `None` — hence the tool's `or {}` + try/except.
- Tests: `tests/test_visual_tool_contract.py` 42 passed (module incl. new section 5), 8 neighbouring permission/gate modules 197 passed.

TESTING TRAP LEARNED: adding a category to `required_categories` makes any session dict that OMITS that key fail the outer gate with `Permission denied: Unknown category 'filesystem' required by tool.` (security_gate.py:1576), not the tool's own message. Two pre-existing tests (`tests/test_visual_grain_closure.py:136`, `tests/test_visual_tool_contract.py` `test_worker_context_ask_on_visual_is_denied`) had to seed `filesystem` to reach the branch they actually test. Remember this for any future `required_categories` addition.

INCIDENTAL PRE-EXISTING DEFECT (not fixed, not in scope): `tools/visual_tool.py:442` constructs `ContainerManager(...)` OUTSIDE the `try` that wraps `manager.start()`. Where Docker is unreachable, `infra/container_manager.py:853 docker.from_env()` raises and `execute()` **propagates the exception** instead of returning a `success:false` envelope — breaking the tool's envelope-only contract and, on the agent path, surfacing as a raw tool exception. Small fix (wrap construction, `_fail` on exception); candidate for a follow-up commit.

NEXT: P1 Item B `pids_limit` + the `cpu_quota=100000` literal fix + structural parity test.

## 2026-11-02 — **Item B DONE — `f9133e59` (11th commit on `w7/isolation`).*...

**Item B DONE — `f9133e59` (11th commit on `w7/isolation`).** `pids_limit` ceiling + cpu_quota literal + structural parity test. 7 files, +349/−3. Tests: parity module 13 passed; container/registry/manager/permission-drift aggregate 892 passed, 1 skipped. **NOT pushed — no network; operator pushes.**

**CORRECTED REPO TOPOLOGY (my earlier notes were wrong — use these):**
- The second spec class is **`ContainerProfile`** (`infra/container_registry.py:150`), NOT `ContainerSpec`. A real `ContainerSpec` exists at `security/admission_gate.py:135` and carries no `pids_limit` (covers container_type, lifecycle_class, workspace_id, session_id, image, name, purpose, mem_limit, cpu_quota, oom_score_adj, network_mode, worker_id, read_only). Covered one-way only: admission must never name an axis the create spec lacks.
- **4 hand-set `ContainerCreateSpec(` sites, not 5:** `container_registry.py:318`, `container_manager.py:2122`, `infra/containers/executor.py:1029`, `resource_container_manager.py:1172`. There is no `infra/docker_executor.py`. `thoughtmachine/container_record/hook.py:99-108` is `_EVIDENCE_KEYS`, not a create site.
- Real drift axes = `thoughtmachine/container_record/drift.py:115 _RUNTIME_AXES`. `container_manager.py:702 _EFFECTIVE_INTENT_KEYS` is a *different* mechanism (fill-once reconciliation ownership), not drift comparison.
- `create_hardened_container(client, spec, admission=None, record=False)` = the seam; `infra/container_create.py:447` forwards `pids_limit=spec.pids_limit`.

**THE DESIGN TRAP THIS ITEM TAUGHT:** a new spec field defaulting to `None` is **inert** — no create site passes resource limits, so the spec default is the *only* thing that can carry a real value. `DEFAULT_PIDS_LIMIT` must be the field default (both specs) or the whole feature is a no-op that still passes a naive "field exists" test. Test the *value reaching `containers.run`*, not the field's existence.

**`_RUNTIME_AXES` left untouched on purpose** — snapshots don't record `pids_limit`, so adding it would report permanent false drift (`recorded=None` vs `live=512`) on every container. Reason is in a comment at `drift.py:112-114`. Do NOT implement snapshot support without also handling this.

**`ContainerCreateSpec` has 5 required fields** (`image`, `command`, `name`, `container_type`, `lifecycle_class`) — bare `ContainerCreateSpec()` is impossible; "defaults" assertions must construct minimally and check optionals only. `command=None` gets filled by `__post_init__` from `DEFAULT_COMMAND`.

**MUTATION-TEST PATTERN THAT WORKED (reuse it):** with no `git` in ContainerExec, `cp` each target to `.orig` + `sha256sum` baseline, apply one mutation, run the module, record which test fails, restore from `.orig`, re-hash to prove byte-identical restoration, `rm` backups. Four mutations (drop seam forward / restore 100000 literal / remove allowlist entry / revert default to None) each reddened exactly ONE distinct test — load-bearing but **not redundant**. Results: 4 mutations → 4 single points of failure.


2026-11-03 — W8 backlog filed, and three of four handed-down tickets refused (Gen 56b).

This file is **gitignored** (`.gitignore:98` excludes `knowledge/personal/` wholesale; the `!.thoughtmachine/knowledge/personal/` at `:250` cannot re-include anything, because git never descends into an excluded directory). Anything written here is live for the next agent but **cannot be committed**. The committed copy of this backlog lives in `project/status.md`.

Verified against `dev` `f419c721`, 2026-11-03:
1. **Core Stats UI badge — OPEN.** Not investigated; no cite supplied.
2. **`"paused": "PAUSED"` — WITHDRAWN.** `web_ui/backend/bridge.py:3163` is the correct line, but the entry feeds `:3171` `state_changed`, which `web_ui/frontend/src/components/TabBar.jsx:23` consumes. The companion "dead `'paused'` handler" at `agent/presenter/event_processor.py:78` does not exist (no `paused` match in the file; line 78 = `elif event_type == 'stop_reason':`). Real residue is the `.get()` fallback at `:3170` — an Inert Default Trap, deferred as cosmetic.
3. **`docs/design-worker-lifecycle.md` drift — CONFIRMED, both bounds.** `_park_event`: `1123→1141` (+18); park loop `2436→2889` (+453) and `2685→3167` (+482). 99 `worker_thread.py:` cites to re-pin — script it, don't hand-edit.
4. **`tools/visual_tool.py:442` — WITHDRAWN, already fixed.** 442 is a comment; the `ContainerManager` construction is inside a `try` → `_fail`, and `start()` has its own. Filing it would have been a phantom ticket.

Two corrections to my own earlier readings, recorded because I nearly filed on them: I first wrote that `bridge.py`'s `"paused"` was at 3164 (wrong — I was reading `agent/presenter/bridge.py`, a path that does not exist; the file is `web_ui/backend/bridge.py`), and I first concluded `event_processor.py` had no `paused` handler by grepping that same non-existent path. The operator's line numbers were right; my "corrections" were the error. **Verify the path exists before you trust a match or a miss.**

Also found while verifying: `_allocate_generation` (`tools/workspace/worker_thread.py:3467-3513`) takes `FileLock` around only `os.replace` (`:3502`), while reading the counter at `:3482`/`:3486` and computing `base+1` at `:3492` outside it — and degrades to an **unlocked** write when `FileLock is None` (`:3500`/`:3503`). Real race; P3 makes it routine. Banked as "The Epoch Race" in `project/working_agreements.md`.


## 2026-11-03 — **S2 (Process Transport) — prepared handoff, not started. Bl...

**S2 (Process Transport) — prepared handoff, not started. Blocked on host merge + worktree cleanup.**

State at hand-off: `w8/p3s0` is green (6269 passed, 67 skipped, 5 xfailed, 12 subtests, 0 failed) with 6 local commits, NOT pushed — this session's grain is `git: write_on_feature_branch` but `network: banned`, so `push`, `gh pr create/merge` and `git worktree remove` are all operator-only. Nothing in S2 may begin until `.worktrees/w8-p3s0` is known to survive, because the planned host cleanup is `git worktree remove --force .worktrees/w8-p3s0` and would delete in-progress work.

Deliverables for S2, in dependency order:
1. **Read `docs/design-worker-runtime-process.md` in full first.** It is the authority for S2 and was re-restored in `73b1d325` after the W7 squash dropped it; do not implement from the commit messages alone. Confirm the §-numbering for the transport, the supervision loop and the escalation policy before writing code.
2. **Process spawning** with `multiprocessing.get_context("spawn")` — "spawn", not "fork": the API server holds live LLM clients, sockets and locks, and fork would duplicate them into the child. The child entry point must be importable and picklable.
3. **socketpair** as the transport, with the S0 codec moved intact across the boundary. S0 lives in `tools/workspace/worker_runtime_protocol.py` (frame codec, `v:1` envelope, per-direction `seq`, `FrameDecodeError`/`FrameEncodeError`/`UnexpectedFrameError`, `ExpectedFence`) and `tools/workspace/worker_runtime.py` (`WorkerRuntimeHandle`, `WORKER_RUNTIME_MODE`). `ExpectedFence` was defined locally on purpose: `command_channel.py` is filesystem-bound and must NOT be importable inside the child.
4. **`protocol_rejects` threshold and escalation** — count malformed/foreign frames per direction, and escalate rather than ignore past the threshold. Design doc owns the number and the escalation policy; S0 deliberately left it out because it is supervisor policy, not codec behaviour.
5. **Flip `WORKER_RUNTIME_MODE` to `process`** for the worker path only, keeping `thread` working so the 5820-test suite stays green while the seam is exercised.

Constraints carried forward:
- Unknown-`kind` stays fatal, unknown extra payload keys stay ignored; `FrameEncodeError` must stay a SIBLING of `FrameDecodeError` (one `except` must never swallow both).
- The 1 MiB cap is on the JSON body, not on the framed message, and is enforced on encode AND decode.
- Generation allocation is fail-closed now: a worker that cannot be given a strictly greater epoch must not spawn. Do not reintroduce any `except Exception: pass` around it — 13 tests were silently leaning on the old swallow and had to be switched to `tmp_path`.
- `seq` increments under a lock; duplicate `seq` is fatal at the receiver.

Open items deliberately not in scope: `bug/paused-state-never-emitted` (HIGH, filed), `docs/worker-lifecycle-citation-drift` (LOW, filed), `feat/core-stats-badge` (MEDIUM, filed), and the still-unexplained full-suite-order flake `tests/test_worker_tray_truth_fields.py::test_paused_manually_true_only_for_manual_only_pause` — it passes alone and in the full suite now without having been modified, so it is green-on-observation, not fixed. Needs its own ticket plus a bisect, not a guess.

Known hazard to fix while in this area: `FileLock` built from a path derived from caller input will silently lock the cwd — `Path("<MagicMock...>").parent` is `.`, and a red test run left 26 `<MagicMock name=...>.lock` files in the worktree root. Lock paths should be resolved and validated, not trusted.

## 2026-11-03 — ## S3b shipped (`w8/p3s3b` @ `32173f5a`); 3 open items carri...

## S3b shipped (`w8/p3s3b` @ `32173f5a`); 3 open items carried forward

**Done:** shared `CANCEL_TERMINAL_STATUSES` (one object, both modes), tested handle seam (`_RUNTIME_HANDLES` empty in prod, `runtime_handle_for` never raises, non-None branch covered by a fake handle), `_poll_command` untouched. 267 passed.

### OPEN — needs an engineer decision (not a coding task)
1. **Should `detaching` be terminal for cancel?** `detaching` is a real assigned status (it precedes `detached`). The S3b brief specified the exact set `{killed, detached, error, completed}`, so `detaching` currently **accepts** a cancel: the flag is set, `"accepted"` is reported, and nothing is interrupted because the worker is already leaving. Refusing during `detaching` would be the more honest answer. Not changed, because it was out of the specified set.
2. **`_turn_cancel` between-turns gap** (filed in `bugs_and_fixes`). Accepted + silently discarded. Three candidate fixes, all requiring a semantics choice: clear at turn end (kills the *next* query — likely worse), refuse when the child knows the flag will be cleared before it is read, or persist in the supervisor's ack slot until consumed/expired. Recommend folding into S4 with the runtime bridge.
3. **`completed` rung of the cancel ladder (§5.4)** still unimplemented. With only rung 1 emitted, `"accepted"` means "the flag is set", not "the turn stopped", and nothing ever corrects the claim. This is why item 2 is currently unobservable to a caller.

### COSMETIC, unfixed
`tools/workspace/worker_runtime.py:219` has a triple blank line (left by the S3b insertion, before `class InvalidRuntimeModeError`). No lint gate runs in the test selection, and the repo already contains 4 such spots in `web_ui/backend/workspace_routes.py`, so it was not worth a worker round trip. Fix opportunistically.

## 2026-11-03 — ### S4a SHIPPED `2ccc1a1d` (branch `w8/p4sa`… correction: `w...

### S4a SHIPPED `2ccc1a1d` (branch `w8/p4sa`… correction: `w8/p3s4a`, off `32173f5a`, unpushed) — 4 files, +512/−13
`tools/workspace/worker_thread.py`, `worker_runtime.py`, `tests/test_worker_runtime_seam.py`, `test_worker_runtime_control.py`. Verified independently: **214 passed, exit 0**, no skip/xfail/.only, `CANCEL_TERMINAL_STATUSES` defined once, reached by `is`-identity from `worker_runtime_main`.

**Delivered:** `frame_sink` kwarg + `_emit_frame` (never raises) + one `WorkerState` per `_write_status_file` after lock release; `WorkerRuntimeHandle.on_frame` cache; `state()` process mode via cache→mirror (D2 i); `cached_frame_age_seconds` (D1 i); `detaching` in the terminal set.

**3 items needing an engineer ruling before S4b/S4c:**
1. **D1 deviation:** `on_frame` caches *receipt* time, not `Heartbeat.at`. `Heartbeat.at` is ISO-8601 **text**, not epoch float, so "cache `at`" required an unstated parse decision. Worker chose receipt time citing clock skew. Sound but not what D1 said. Decide before S4c.
2. **`workspace_dir` blocker** (see bugs_and_fixes): `spec_from_worker` raises `RuntimeSpecError` on a real `WorkerThread`. Fix (a) one-line `self.workspace_dir = workspace_dir` vs (b) relax `spec_from_worker`.
3. **`frame_sink` threading through `_build_worker` DEFERRED** (approved S4a step 3, not done). Three verified blockers: `ProcessWorkerRuntime.__init__` has no callback/sink param (0 hits for callback|handler|sink); child-side `_Outbox`/`FrameEmitter` is constructed *after* `_build_worker`+`start()`; and no production construction site exists. Threading it alone ships a producer with no consumer.

**S4b plan change caused by the probe:** there is NO single event egress (six families; see system_architecture). Hooking `_publish_event`+`_publish_global_event` covers only 2 of 6. Genuine choke point is `EventBus.publish` (`agent/events.py:486`). Re-plan S4b before dispatch.

## 2026-11-03 — ## S4b pre-dispatch audit COMPLETE (D1-D4 clean) — S4b must ...

## S4b pre-dispatch audit COMPLETE (D1-D4 clean) — S4b must be split, and has a producer-no-consumer gap

**Committed** on `w8/p3s4b-fix` (off S4a `2ccc1a1d`), unpushed, tree clean, 51 passed/EXIT=0 on the two touched test files (seam 41 + process 10):
- `74f2ee86` worker runtime: give WorkerThread a workspace_dir so spec_from_worker can rebuild it
- `fb7f72be` worker runtime: cache the heartbeat's own tick beside the receipt clock (D1)
Independently re-verified before commit (not taken from the worker): V1 `self.workspace_dir: Path = workspace_dir` at worker_thread.py:1014 with `from pathlib import Path` at :24; V2 `Heartbeat` genuinely imported at test_worker_runtime_seam.py:22; V3 `_last_frame_at` = 0 hits repo-wide, helpers defined once (heartbeat_age_seconds:294, frame_arrival_age_seconds:322); V4 `51 passed, 25 warnings in 16.88s`, EXIT=0.

**Audit results (see `system_architecture` for the file:line substrate):**
- D1 PASS — no publish hook; attachment is `subscribe(None, cb)` wildcard; zero subclasses; per-worker bus already exists at worker_thread.py:2763.
- D2 PASS, but the premise was wrong — all nine inline sites already carry `worker_name` (validator-enforced) + `metadata.source`/`session_id`. No stamping mechanism needed. `WORKER_NAME_CONTEXTVAR` exists but is turn-scoped and set to `owner_identity`.
- D3 PASS with a hard ordering condition — a parent-process pump can register a bus and have bridge.py pick it up with **zero bridge.py edits**, but only if registration precedes any `WORKER_SPAWNED` publish on the parent's global bus: the spawn handler retries for 1.25 s then gives up forever, and discovery runs exactly twice (bridge.py:743, :2733).
- D4 FAIL-for-one-dispatch — child sink + `_route` branch + sink threading + pump + registry registration + WORKER_SPAWNED republish + outbox ordering race + end-to-end test, across two processes.

**THE TRAP (mirrors RULING 3 exactly):** `WorkerRuntimeHandle` has ZERO production construction sites and `register_runtime_handle` has zero callers, so a pump living on the handle would be constructed only by tests — a sink and a pump that production never instantiates, i.e. the same "producer with no consumer" the engineer already accepted as unacceptable. S4b must either include the production construction site or be explicitly labelled test-only plumbing with the gap named in the commit message.

**RECOMMENDED SLICING** (to be confirmed by engineer):
- **S4b1 (child half, one dispatch):** in `worker_runtime_main.py`, create `_Outbox`/`FrameEmitter` BEFORE `worker.start()` (fixes the 177-vs-178 ordering race); wildcard-subscribe the child's `global_event_bus` **and** the resolved worker's `_event_bus`; translate `BaseEvent` → `Event` frame via existing emitter. Per-worker attribution comes free from the envelope (`worker=`/`instance=`) and from the fact that one child = one worker. Testable in-process, no bridge, no parent.
- **S4b2 (parent half, one dispatch):** `_route` branch for `event`/`heartbeat`/`worker_state` in `worker_runtime_process.py`; thread the sink through `ProcessWorkerRuntime.__init__` (currently no param); call `on_frame` in `_ensure_process_runtime`; pump registers a parent-side bus in `WorkerRegistry` **before** republishing `WORKER_SPAWNED` on the parent's global bus; end-to-end test asserts child publishes → parent subscriber receives.
- **S5 or explicit gap:** who constructs `WorkerRuntimeHandle` in production (`workspace_routes.py:410` currently always misses). Do not silently leave it.

**NO protocol widening needed** — `Event`/`Heartbeat`/`WorkerState` already exist in `worker_runtime_protocol.py`; `FrameEmitter` stamps worker/instance/epoch into the envelope.

## 2026-11-03 — ## 2026-11-03 — S4b → S5 GAP recorded (engineer ruling Gen 5...

## 2026-11-03 — S4b → S5 GAP recorded (engineer ruling Gen 57, item 2)

**Open item that must not be lost: `WorkerRuntimeHandle` has no production construction site.**

After S4b1 (child-side event translation) and S4b2 (parent-side frame routing) land, the worker-event
pipeline is **plumbing with no producer** — nothing in the running product constructs a
`WorkerRuntimeHandle` or calls `register_runtime_handle`, so the seam is test-only.

Per engineer ruling this is **S5**, deliberately not folded into S4b2. Full statement, evidence
(file:line, HEAD `fb7f72be`) and five acceptance conditions:
`.thoughtmachine/working_docs/s4b-to-s5-gap.md` (doc_id `e349e629a081`).

Anchors: `tools/workspace/worker_runtime.py:97-101` (says it in-code);
`web_ui/backend/routes/workspace_routes.py:410` (always returns `None`);
`ProcessWorkerRuntime.__init__` at `tools/workspace/worker_runtime_process.py:294-300` (no sink param);
`on_frame` zero production callers.

**Reporting rule while this is open:** do not describe S4b as "worker events now flow to the parent/UI".
Correct phrasing: "transport plumbing complete, unreachable from the product pending S5."

Substitution flag: the engineer asked for this to go in `status.md`. No `status.md` exists — not in
`.thoughtmachine/working_docs/` (232 docs listed, none by that title) and not in the KB. Recorded here
(this file *is* the project status record: its `Current Status` section is what `_mode_status` reads) plus
the working doc. Flagged as a substitution rather than silently claimed as compliance.

## 2026-11-03 — 2026-11-03 — S4b1 COMMITTED on `w8/p3s4b1` as `9e3b01de` ("S...

2026-11-03 — S4b1 COMMITTED on `w8/p3s4b1` as `9e3b01de` ("S4b1: forward child agent events as `event` frames on the runtime wire"), 2 files, +343/-1, tree clean after commit, NOT pushed. Branch chain unpushed: `w8/p3s3b` @32173f5a → `w8/p3s4a` @2ccc1a1d → `w8/p3s4b-fix` @fb7f72be → `w8/p3s4b1` @9e3b01de.

All four load-bearing claims verified by me, not taken on trust: (a) `_Outbox._run` already calls `encode_frame(self._emitter.emit(message))`, so the callback correctly does NOT encode; (b) `Event` in `worker_runtime_protocol.py` has `KIND="event"`, `_FIELDS=(("event_type",str),("data",dict))`, and `"event"` is already in `KINDS_BY_DIRECTION[DIRECTION_FROM_RUNTIME]` — no protocol widening; (c) `WorkerThread.event_bus` property exists at L1234 returning `self._event_bus`; (d) that `_event_bus` is constructed only at L2763 inside the thread body (`EventBus()`), while `__init__` (L1176) sets it to `None` — which is why the 5 s bounded attach poll is necessary and not laziness; a proper "bus created" hook in `worker_thread.py` is the future fix.
Test evidence, run by me in Docker: `tests/test_worker_runtime_child_events.py` + `_seam` + `_process` → **57 passed, 25 warnings, EXIT=0** in 16.09 s. Warnings all pre-existing (pydantic V1 `@validator`, ToolBase field-name shadowing).

NEXT: S4b2 (consumer side) — `_route` branch in `worker_runtime_process.py` for `event`/`heartbeat`/`worker_state`; thread a `frame_sink`/`on_frame` param through `ProcessWorkerRuntime.__init__`; wire the pump in `_ensure_process_runtime`; D3 invariant — register the parent-side bus BEFORE any `WORKER_SPAWNED` publish, with an explicit ordering test; end-to-end child→parent test. S4b2 must consume the NESTED shape (`data["data"]["worker_name"]`), must tolerate pre-`hello` `event` frames, and must expect double frames where a path mirrors to the global bus. S5 still owns the production construction site (doc `e349e629a081`).

## 2026-11-03 — ## W8 S5 (runtime frame sink, production wiring) — code gree...

## W8 S5 (runtime frame sink, production wiring) — code green, BLOCKED on one ruling

Branch `w8/p3s5` off `ad9eff0c` (which is `w8/p3s4b2`, accepted).
- `a7adf6af` S5-A — 3 files, +262/−2. Adds `attach_thread_frame_sink()` in
  `worker_runtime.py`, calls it from `Worker._action_spawn` before `thread.start()`,
  makes `_heartbeat_tick` emit a `Heartbeat` frame alongside the existing global-bus
  publish. Green: 4 new tests + 232 across the six runtime suites.

### Open decision (engineer)
`_RUNTIME_HANDLES` registration was deliberately NOT done. `workspace_routes`
`_write_worker_command` early-returns into `_dispatch_via_runtime(handle, action)` when a
handle exists, which never writes `command.json` and never builds a `CommandFence` — so
registering the handle silently removes the only cross-process command transport for
stop/pause/resume (route `getattr(handle, verb)()` also has no try/except). Candidates:
(a) try/except around `_dispatch_via_runtime` with fall-through to the fenced
`command.json` write — needs `web_ui/backend/workspace_routes.py`, currently forbidden;
(b) register only in process mode (unreachable today, `WORKER_RUNTIME_MODE` unset);
(c) defer to S6.

### Known loose ends carried forward
- No behavioural test that `_action_spawn` leaves a live `thread._frame_sink`; the only
  guard is an `inspect.getsource` string check.
- Double-frame dedup needs `bridge.py` (forbidden) ⇒ deferred. In practice the child has
  `_frame_sink is None`, so no duplicate heartbeat is produced today.
- 5s child EventBus poll left as-is.

## 2026-11-03 — ## 2026-11-04 — S6 preconditions (carried by engineer ruling...

## 2026-11-04 — S6 preconditions (carried by engineer ruling from the W8 S5 session)

Recorded now so it is not lost between generations. **Two separate things must happen in S6, in this order.**

### (a) The registration gate — three steps, do not reorder
Engineer ruling (Gen 57, S5): runtime-handle registration was **deliberately deferred**, because registering the handle today would be actively harmful. Current `_dispatch_via_runtime` returns early on success, which would skip the `command.json` write and the `CommandFence`, there is no `try/except` (⇒ a raising handle becomes a 500), and `detach()`/`pause()`/`resume()` on the handle are not behaviour-neutral.

S6 deliverable, in this order:
1. Wrap `_dispatch_via_runtime` in `try/except` with **fall-through to the fenced `command.json` write** on failure.
2. Add a test asserting the fenced write **still happens when the handle raises**. This test is the gate.
3. **Only then** register the handle.

Behavioural test is the gate — not a green suite, not a review opinion.

### (b) Two dead helpers that look like they work — decide or delete
Verified by call-site enumeration, not by grep hits:
- `heartbeat_age_seconds` — `tools/workspace/worker_runtime.py:294`
- `frame_arrival_age_seconds` — `tools/workspace/worker_runtime.py:322`

**Both have ZERO production call sites.** The only mentions are docstrings/type text at :272, :273, :313, :332, :398, :401, :517, :521. (Do not be fooled by the dict key `"heartbeat_age_seconds"` at `worker_lifecycle.py:169` and `:247` — that is an unrelated payload field built from `self._heartbeat_age(...)`, a different object.)

Why it matters: after `a7adf6af`, **thread-mode** heartbeats do now emit `Heartbeat` frames **in the parent process**, so the name reads as connected to live behaviour. But the **child** still runs with `_frame_sink is None` (`frame_sink` appears **0 times** in `worker_runtime_main.py`), so there is no path on which these two helpers could be consulted anyway.

S6 must pick one and say so out loud:
- **wire a sink into the child** and give these helpers a caller, or
- **formally accept heartbeats-as-events** and **delete both functions**.

Not allowed: leave them in place looking functional. They are currently the exact shape of thing that makes the next auditor believe a liveness signal is monitored when nothing reads it.

## 2026-11-03 — ## S6b (worker runtime) — OPTION A taken: the Heartbeat seam...

## S6b (worker runtime) — OPTION A taken: the Heartbeat seam is wired

The child's `Heartbeat` producer (`worker_thread._heartbeat_tick` → `_emit_frame`, landed in S5) and the parent's consumer (`WorkerRuntimeHandle.on_frame`) both already existed. The only thing missing was that process mode never installed a sink, so `_emit_frame` no-oped and the supervisor's `_last_heartbeat_at` cache stayed empty. Fixed with one assignment in `worker_runtime_main`, placed after the outbox is built and before `_subscribe_child_events`/`start()`: `worker._frame_sink = outbox.put`. No `worker_thread.py` change, so the two orphaned helpers (`heartbeat_age_seconds`, `frame_arrival_age_seconds`) were deliberately NOT deleted — they now have a live feed in process mode instead of being dead code.

Commit: `33b83052` (S6b code + test), `44ba058b` (dispatch-fence design placeholder + .gitignore negation). Branch `w8/p3s6b`.

Left for the design pass (do not "fix" opportunistically):
1. `WorkerState` frames now also cross the socket in process mode (one per status write, gated on `_frame_sink is not None`), in addition to each `Heartbeat`. Same as thread mode, but new traffic on the wire and it burns `seq`. Decide whether the child sink should be filtered to `Heartbeat` only.
2. `docs/design-worker-dispatch-fence.md` — the `force=True` spawn observability placeholder. Next major wave.
3. `tests/test_worker_runtime_process.py:188-212` (`test_seq_starts_at_one_per_direction_and_advances_independently`) pins child `seq` 1..4. Verified structurally safe today: its `_Fake` is a plain `threading.Thread` with no `_emit_frame`/`_write_status_file`, so it cannot emit frames by construction, not by luck. If that fake is ever swapped for a real `WorkerThread`, this test breaks first.

## 2026-11-03 — ### W8 S6c — status: sweep GREEN, merge BLOCKED on missing t...

### W8 S6c — status: sweep GREEN, merge BLOCKED on missing tool verb

Swept all **461** test files on `w8/p3s6b` in 12-file slices with the CI marker filter, plus the separate `web_ui/backend/tests` job (**300 passed, 5 xfailed** in 11.08s). Aggregate: **6,061 passed, 64 skipped, 8 errors + 2 failed**, which reconciles to the 6,135 tests collected under the filter (3 marker-deselected).

The only non-passing items are the two **dev-confirmed pre-existing** pollution reds (`test_vault_bootstrap.py` 8 errors; `TestWorkerPauseResumeSemantics` 2 failures) — see `bugs_and_fixes`. No W8 regression found.

**Blocked:** the ruling's step 2 (`git checkout dev` → `git merge w8/p3s6b --no-ff` → leave local, no push) **cannot be executed** — `GitWriteTool` exposes no `merge` operation and no other path to a merge commit exists. Everything is safe on the branch; nothing is pushed.

Divergence measured for the handoff: `dev` = `dddcd6d4` (one commit past merge base `f419c721`: a KB/docs commit), `w8/p3s6b` = `44ba058b`, working tree clean. Not a fast-forward, so `--no-ff` will create a real merge commit; conflict risk is low (docs commit vs `tools/workspace/*`, `tests/*`).

Operator command once someone can run it:
```
git checkout dev
git merge --no-ff w8/p3s6b -m "W8 Process Isolation: S2-S6 transport, control, and events"
# and, only when network is allowed:
git push origin dev
```


## 2026-11-03 — ## TOOLING DEFECT (open) — knowledge base has no archive/pru...

## TOOLING DEFECT (open) — knowledge base has no archive/prune verb; domains growing unbounded

**Reported:** by the orchestrating agent after live use.
**Status:** OPEN — logged for near-future tooling wave.

### Symptom
`bugs_and_fixes` reached **~114 k tokens**; `lessons_learned` **~32 k tokens**. `KnowledgeBaseTool` warns on every `append` ("This file is now ~N tokens. Consider archiving old entries…") but offers **no way to archive**: the exposed modes are `list`, `read`, `append`, `update`, `status`, `search`, `create_domain`, `summary`. There is no `delete`, `archive`, `prune`, or `rotate`.

### Consequences
1. **Reads become context bombs.** Any `mode=read` of `bugs_and_fixes` is a ~114 k-token pull. A single such read can consume the whole working budget.
2. **Mitigation is weak.** `max_tokens` truncates arbitrarily; `section=` only helps where the file has consistent headings, which appended free-form entries do not.
3. **Pressure is wrong-way.** The "consider archiving" warning pushes work onto an agent that structurally cannot archive, so the only rational behaviour is to ignore the warning — which trains agents to ignore KB prompts generally.

### Proposed fix (any of these)
- An `archive` mode: move entries older than `<timestamp>`/before the Nth entry into `bugs_and_fixes/archive/<year>.md`, leaving an index line behind.
- A `rotate` mode: when a domain exceeds a token threshold, spill the oldest N entries into a dated sibling domain automatically on append.
- Expose entry-level addressing (`search` returning stable entry ids) so `update`/`delete` can target a single entry instead of rewriting a whole file.
- At minimum, a `read` mode of `tail` (last K entries) so a fresh agent can catch up cheaply without a full pull.

### Related tooling gaps logged at the same time
- `git_read` has no `diff_stat` / path-filtered diff. Auditing two branches cost ~8 k tokens where a `--stat` would have cost ~200. Ask: `diff` with a `stat=True` flag, and honour `file_path` on `diff` to restrict scope.
- `git_write` has **no `branch_delete`** operation (surface is commit/init/clone/push/branch_create/checkout/stage/unstage/worktree_*/stash_*). The agent was instructed to delete two dead branches and could not; branch deletion is therefore operator-only by design or by omission. If omission, add it behind the existing `git_write` grain with a guard against deleting the checked-out branch and unmerged branches.

## 2026-11-03 — ## FEATURE (open) — Parent → Child System Event Injection Qu...

## FEATURE (open) — Parent → Child System Event Injection Queue

**Title:** Feature: Parent → Child System Event Injection Queue
**Status:** OPEN — design ticket only. **Explicitly NOT part of S7a.** Do not implement while S7a is in flight.

### Context / problem
The child process's LLM runs **blindly** with respect to outer-system changes: permission updates, permission ceilings, workspace config changes, token/quota state. It discovers a change only by *failing* a tool call with `PermissionDenied` and inferring from the error.

Historically the Core injected system messages into the prompt (e.g. "out of tokens"). Since permissions were divorced from the core config, **there has been zero injection** of outer system changes. The LLM's picture of its own permissions is a stale snapshot from spawn time.

### Why W8 makes this tractable now
With process isolation there is a real IPC boundary: the parent (Kernel/supervisor) no longer needs to reach into the Core's memory or mutate its prompt state — it can send a **distinct frame** over the existing socketpair. This is a naturally additive frame type, not a refactor of the prompt builder.

### Proposed design
- **New frame type**, parent → child, e.g. `InjectSystemEvent` (name TBD), carried on the existing runtime protocol.
- **Child-side bounded queue**, bounded by **character count** (suggest ~500 chars max), not by event count.
- **Coalescing:** multiple changes arriving before the next turn collapse into a single synthetic system message (e.g. "System Config Updated: permissions.filesystem now `read`; workspace path changed; …"). N permission changes in a turn ⇒ **one** injection, never N.
- **Delivery point:** the **start of the next LLM turn** — not mid-turn, not immediately on arrival. Never mutate the prompt of an in-flight turn.
- **Idempotence:** if the coalesced content equals what was already injected last turn, suppress it (no repeated noise).
- **Precedence/truncation policy:** when over the char budget, drop the oldest/least-load-bearing detail first and keep a `(+N more changes)` marker, so the model knows the message is lossy rather than silently incomplete.

### Open design questions to resolve before implementation
1. Which changes are eligible? Starting set: permission grant/ceiling changes, workspace path switch, git identity, token/quota warnings. Keep the set explicit and allow-listed — this is a prompt-injection surface, so an arbitrary parent-supplied string must NOT be forwardable.
2. **Trust boundary:** the frame must be structurally typed (like `ExpectedFence`, which deliberately does not import the higher-level fence class to stay stdlib-only), not free text, so a compromised/buggy parent cannot inject arbitrary instructions into the child's prompt.
3. Ordering vs. the existing `SeqTracker` monotonic `seq` — injection frames must not break the strictly-increasing sequence contract.
4. Interaction with the quarantine logic in `_poll_command`: an injected event must never be mistaken for a stale command.
5. Does the injection need to survive a force-respawn? (Probably re-derive from live state on spawn rather than replay.)

### Files likely touched (from the S7a investigation)
`tools/workspace/worker_runtime_protocol.py` (frame type + decoder), `tools/workspace/worker_runtime.py` / `worker_runtime_process.py` (parent send path), the child's turn-loop prompt assembly, and the permission-change broadcast sites in `web_ui/backend/` (which today update state but notify nobody downstream).

## 2026-11-04 — ## W9 (feature ticket, operator-requested): Worker Configura...

## W9 (feature ticket, operator-requested): Worker Configuration & Workspace Templates

Filed during S7b at the operator's direction. Not part of S7b; do not start it here.

**Worker configs must be mutable at runtime.** A running worker needs its parameters (provider, temperature, max_turns, and reasoning effort) to be updatable without a respawn. Since workers now run in their own processes, the mechanism is a `ConfigUpdate` frame over the existing socket, applied by the worker at the start of its next query — not mid-turn, so a config change cannot alter the semantics of a turn already in flight. The UI today exposes temperature, max turns and critical threshold; **"thinking intensity" (reasoning effort) is missing from the config schema and must be added.**

**Global template vision.** A worker should be a "physical" thing with configurable parameters, spawnable from templates imported into a workspace. Templates are the delivery mechanism for the machine-model security doc: a Website-Hosting workspace imports a template that gets web credentials but no host access; an EE workspace imports one that gets the FEM solver but no web credentials. The three gates (Kill Switch, Workspace Ceiling, Session Grant) are the substrate that makes an imported template bounded by its importing workspace rather than by what the template used to be allowed to do. So a template must never carry its own permission grant — it carries requirements, and the importing workspace's ceiling decides what is actually granted.

Design constraints worth remembering when this is picked up: (a) main agent and worker agent are structurally the same agent; the only real difference is memory retention (the main agent keeps the full session transcript, a worker only its last summary) — so config machinery must not fork into two kinds; (b) a template import must be auditable (what was granted, by which ceiling), because that is the point of the ceiling gate.

## 2026-11-04 — ## W10 — filed at the end of the S7b journal workstream (202...

## W10 — filed at the end of the S7b journal workstream (2026-11-04)

1. **`recoverable` has NO reader — the DETACH park still loses the turn.** WP4 writes `status="recoverable"` + terminalizes the job as `interrupted`, but grep finds only the definition (`inflight_journal.py:137`), a docstring mention (`worker_thread.py:2266`) and the WP4 write (`:3005`). Nothing replays it. `_adopt_predecessor_journal` deliberately refuses it ("the RESUME path's business") — and that path does not exist yet. So today: crash/SIGKILL/kill ⇒ the turn is recovered by adoption; detach ⇒ the turn is parked and dropped. Needs a resume-path reader with a real owner. NOW DOCUMENTED as a known limit in `docs/design-worker-lifecycle.md` Q2E.
2. **`inflight_journal.py`'s module docstring lies**: still says the journal "has no callers in the worker yet". It has five write points and an adoption path. One-line fix, but it is a code commit — deferred so the docs slice stayed docs-only.
3. **Canonical breadth split needed in CI.** The full non-docker/non-e2e suite is ~900s in one invocation and gets killed by the command cap; the four-group split (see lessons_learned 2026-11-04) is ~521s total. The repo should own this split rather than have each agent rediscover it.
4. **Cross-process liveness detection** (named limitation of S7b-4): a fresh process's in-memory registry is empty, so a successor spawned while its predecessor still LIVES will treat that predecessor's directory as adoptable and steal its turn. Future discriminator: the unfenced `status.json` heartbeat. Out of scope for S7b, documented in Q2E and in the test module's own docstring.
5. **W9 still open** (mutable worker config via `ConfigUpdate`; "thinking intensity" missing from the UI schema; global template import bounded by the Workspace Ceiling).

## 2026-11-04 — S7c design-pass recon findings (design doc `.thoughtmachine/...

S7c design-pass recon findings (design doc `.thoughtmachine/working_docs/s7c-heartbeat-watchdog.md`, 2026-xx-xx, branch `dev` @ `fec9c099`).

Material discovery beyond the brief: the codebase ALREADY has two heartbeat-staleness handlers, and **neither one runs in production**:
1. `PeriodicStaleCheck` — `tools/workspace/worker_manager.py:135` (class), `_check_once` `:179`, stale branch `:190-194`, `_interrupt` `:395`, `start_stale_check` `:804`. **Zero production callers of `start_stale_check`** → the thread is never started. Even when started it does not kill: past grace it calls `_interrupt` → `thread._terminate_tracked_executions()` (fallback `tracker.terminate_all`), i.e. it only terminates in-flight blocking executions. No status write, no event, no journal reason. The only `kill()` in that class is in the detached-TTL pass (`_check_detached_ttl` `:207` → `thread.kill()` `:308`), unrelated to heartbeat staleness.
2. `WorkerLifecycleObserver` — `tools/workspace/worker_lifecycle.py:38`; `_is_stale` `:143`, `_is_hung` `:148`, `check_stale_transitions` `:199`. **No production caller of `check_stale_transitions`** → the periodic scan is never driven; the observer only notices staleness on an *incoming heartbeat event* (`_check_stale_for`), so it needs new traffic to notice silence. Its callback `_on_worker_stale` (`worker_thread.py:262-317`) also only terminates executions, never kills, never journals.

Shipped heartbeat constants (do not invent new ones without reconciling): `HEARTBEAT_INTERVAL_S = 30`, `HEARTBEAT_STALE_AFTER_S = 600` at `agent/config/defaults.py:41`/`:43`; `WORKER_HUNG_GRACE_S = 0` at `:84` (comment `:83` "stale worker is immediately hung" → with shipped defaults stale ≡ hung). 600 s stale is longer than a user waits; 30 s is loop-bound and cannot survive a long tool call.

Producer side: `_heartbeat_tick`/`_tick` at `worker_thread.py:4606`; publishing call sites `:3518`/`:3582`/`:3854` are all OFF the query-request path; `:2944` is a per-turn stamp that emits neither event nor frame. So the published heartbeat is loop-bound — during one long blocking tool call it goes silent (matches the ~475 s observed silence). Transport, however, is already built: `Heartbeat` producer `worker_runtime.py:805`, sink caching both producer ts and local receipt `:772`/`:780-798`, reader daemon thread `worker_runtime_process.py:384-389`/`:827`, age helpers `worker_runtime.py:333`/`:368`/`:396` (`None` on absence) — with **no consumer anywhere** turning those ages into an action.

Consequence for the design: S7c is not "build a watchdog"; it is (a) give the heartbeat a non-loop-bound producer, (b) wire ONE consumer to the existing age helpers, (c) escalate through the existing `kill()` (`worker_runtime_process.py:541`) only after the cooperative `cancel` path refuses (`:570-600`). Also: the parent cannot journalize a kill (no `CommandFence`, no `worker_dir` on the handle — `worker_runtime.py:876-880`; query_id only `:483`/`:486`), so either the child honours the kill on its own control-reader thread and writes `_journal_cancel` (`worker_thread.py:1854`) as today, or the child is gone and the NEXT spawn reconciles via `adopt_inflight`. A stranger must never write a dead child's fenced journal.

## 2026-11-04 — ## S7c status — phase A committed, phase B starting (2026-11...

## S7c status — phase A committed, phase B starting (2026-11-04)

**Branch `w8/p3s7c`** off `dev` @ `fec9c099`. Not pushed; operator pushes/PRs.
- `01ff586e` — **S7c-1 phase A: announce-only stale watchdog** (ACCEPTED by engineer). 6 files, +1036/−1. New `tools/workspace/worker_stale_watchdog.py` (441 lines), `tests/test_worker_stale_watchdog.py` (8 tests), constants in `agent/config/defaults.py`, wiring in `worker_manager.py` + `web_ui/backend/server.py`, ticket `ticket-bug-stale-check-never-started.md`.
- **`01ff586e` includes a pre-commit fix of a false safety invariant** (see `bugs_and_fixes`/`lessons_learned`): the shared `global_event_bus` + synchronous publish made "announce-only" false — the watchdog would have terminated in-flight executions of any worker silent >600s. Fixed with a private `EventBus()` + `stale_callback=None`.

### ENGINEER RULINGS RECEIVED
1. `start_stale_check` deviation **APPROVED** — leave it unwired (the old killing watchdog would reintroduce the false positive before Ping exists).
2. **S7c-2 approved as protocol-first**: add `Pong`/`PingAck` frame kind + inbound handler + `ProcessWorkerRuntime.ping()`, tested, **then** S7c-3 the ladder.
3. Hysteresis: add if cheap, else nit. **Decision: filing as nit, see rationale below.**
4. Git tooling bugs → ticket filed in `bugs_and_fixes`, **record only**, no fixing this session.

### OPEN NIT (defer, do not block)
**No hysteresis at the 90s announce threshold** (a worker flapping across the boundary emits one warning per crossing, ~60s apart). Rationale for deferring: while phase A is announce-only this is warning noise only, and in phase B the correct gating signal is not tick-counting but **the Ping failing** — a worker that answers is alive regardless of frame age, which subsumes hysteresis entirely. Fixing it now would mean touching the 8 just-committed tests to buy nothing the ladder doesn't replace.

### NEXT (in order)
1. **S7c-2** protocol ping/pong + `ping()` + tests → commit.
2. **S7c-3** ladder (announce → ping 15s → cancel 15s → kill 15s) behind the existing `_first_announce` gate, using `WORKER_STALE_{PROBE,CANCEL,KILL}_TIMEOUT_S`. **Central safety rule: an answering ping aborts the ladder** so a worker inside a long tool call is never killed. Kill must use the S7b-3 `kill()` path. Do NOT touch `_adopt_predecessor_journal`; S7c does not close the cross-process adoption gap (deferred to W10, `docs/design-worker-lifecycle.md:1240-1243`).
3. **S7c-4/5** UI sees `stale` before the kill; design-doc amendment; `!.thoughtmachine/working_docs/s7c-*.md` `.gitignore` negation; final commit.
4. **W9 (after S7c merges, DESIGN BRIEF ONLY, no code):** Worker Templates & Live Config — live mid-flight change of temperature/max_tokens via write-through cache; operator-defined worker templates (e.g. "Code-Worker" with specific tools/settings); composing vault credentials into a specific template.


## 2026-11-04 — ## OPEN — [FRONTEND] Web UI does not map `worker_paused` / `...

## OPEN — [FRONTEND] Web UI does not map `worker_paused` / `worker_detached`, prints "Unknown event"

**Owner:** frontend / Web UI
**Filed by:** gen57 (agent), on operator report, end of S7
**Severity:** cosmetic (UI only) — the backend behaviour is correct and verified
**Blocking:** nothing. S7 is closed and merged behaviourally without this.

### What the operator saw
Operator exercised the pause mechanism in the live UI. Two things happened at once:

1. **Backend — correct, by design.** The worker was blocked from mutating tools:
   `Tool 'FileEditor' not allowed. Reason: pause. Available tools: Respond.`
   The reading-mode prompt was injected verbatim ("You were paused by the user. Do not
   start new work ... Summarize what you have done ... reply with Respond"), the worker
   stopped editing and answered with a summary. This is the S7b-0 pause contract working
   exactly as intended: graceful wrap-up, no silent kill mid-edit.
2. **Frontend — bug.** The client renders `Unknown event: worker_paused`. The pause
   event reaches the browser but has no mapping in the event → view layer, so the
   operator sees an unhandled-type placeholder instead of a pause indicator.

### Scope
- Map `worker_paused` in the client event dispatcher (it currently falls through to the
  `Unknown event: <type>` default branch).
- Map `worker_detached` in the same place — same defect class, same wave (S7b detach /
  park path), so it should not be fixed twice. Worth auditing the whole event enum for
  other `worker_*` types that were added during W8/S7 and never wired: if the default
  branch is reachable at all, assume the list is not complete.
- Suggested presentation: a paused/detached state on the worker card, not just a toast.

### Acceptance criteria
- Pausing a worker in the UI shows a paused state and produces **no** "Unknown event"
  text anywhere.
- Detaching a worker likewise.
- A deliberate sweep: for every `worker_*` event the backend can emit, the client has an
  explicit branch (or a named, intentional no-op) — no default-branch fallthrough.

### Notes for whoever picks this up
- Backend is not to be touched for this ticket. The event payloads are already emitted
  and are correct; anything that looks missing on the server side should come back to the
  worker-runtime owners as a separate ticket rather than being patched in the client.
- The "Unknown event" placeholder is itself useful as a canary — if it is ever removed,
  the sweep in the acceptance criteria is the only remaining guard, so do that work first.


## 2026-11-04 — ## CORRECTION to the `worker_paused` / `worker_detached` UI ...

## CORRECTION to the `worker_paused` / `worker_detached` UI ticket (same heading as above — read this too)

Verified against the tree before any frontend work starts. My original scope was too broad and slightly wrong; the defect is narrower and more specific than "no mapping in the client".

`worker_paused` **is** already referenced in the frontend — it is NOT uniformly unmapped:
- `web_ui/backend/bridge.py:1069` (backend emits/forwards it)
- `web_ui/frontend/src/.../WorkerOutputPanel.jsx:358, 359, 717`
- `web_ui/frontend/src/.../SessionTab.jsx:1056`
- 2 frontend tests

The "Unknown event" text the operator saw is produced by the **chat event adapter's default branch**:
- `web_ui/frontend/src/.../chat/adaptWorkerEvent.js:21` — `Unknown event: ${type}`
- also rendered at `SessionTab.jsx:1160`

So the real ticket is: **`adaptWorkerEvent` has no `worker_paused` case**, while `WorkerOutputPanel` handles it. Two surfaces disagree about the same event, which is why the operator saw a correct backend pause graceful-shutdown *and* an "Unknown event" line simultaneously.

`worker_detached` is genuinely absent from `web_ui/` entirely (0 hits; the only 14 repo-wide hits are `is_worker_detached` in `infra/container_manager.py:5205,5246` plus tests) — so for that event the original ticket text was accurate.

Revised acceptance criteria: add the missing `worker_paused` case to `adaptWorkerEvent` (route it to the same presentation `WorkerOutputPanel` uses rather than inventing a second one), add the `worker_detached` case, and add a test that asserts **no** event the backend can emit reaches the `:21` default branch. The audit-the-whole-enum point from the original ticket stands and is the durable part.


## 2026-11-05 — ## 2026-11-05 — W11 recon results (durable record; recon pro...

## 2026-11-05 — W11 recon results (durable record; recon produced NO code)

**Q2C orphan reaper — the DOC, not my plan, governs.** `docs/design-worker-lifecycle.md` L715-870. Doc mandates identity in **`status.json` (`owner_pid`, `owner_boot_id` from `/proc/sys/kernel/random/boot_id`, `spawned_at`, stamped at spawn) + a NEW `workers/<label>/heartbeat.json` rewritten every `HEARTBEAT_INTERVAL_S`=30s + two container labels (`thoughtmachine.spawned_at`, `thoughtmachine.instance`)**. It never names `container_record/models.py::Record` ⇒ my earlier plan step (add owner_pid/owner_boot_id to the Record) contradicts the design. Scan is a **label query** `containers.list(all=True, filters={"label": _WORKER_LABEL})`, not record-driven. **Three host sites required**: (1) 4th tuple entry `('orphan-workers', _periodic_registry_has_workspaces, sweep_orphaned_worker_containers)` in `_run_container_sweeps` (server.py:685-688); (2) a startup pass beside :1032 ("a crash-restart IS the event that creates orphans"); (3) extend `cleanup_stale_worker_containers` (:5225) with the same liveness predicate — `_REMOVABLE_WORKER_STATES` stays untouched (:5168), do NOT widen it. Numbers: live<90s (3×30s), `ORPHAN_REAP_AFTER_S`=3600, **two consecutive sweeps**, tick 300s, stop grace 5s, `THOUGHTMACHINE_ORPHAN_WORKER_REAP_AFTER_S` / `THOUGHTMACHINE_ORPHAN_WORKER_DRY_RUN`. **Unknown boot_id ⇒ abstain (never a psutil fallback).** Defer cases: heartbeat<90s+pid dead ⇒ defer one tick; pid alive+heartbeat stale ⇒ defer (wedged). Doc is silent on macOS/Windows.

**Bins (granular permissions) recon.** Real modules: `security/resource_catalog.py` (`RESOURCE_CATALOG` :124, `WORKSPACE_CEILING_VOCAB` :210 — a near-duplicate second table), `thoughtmachine/security.py` (`PERMISSION_SCHEMA` :218 derived view, `SessionPermissions` :107 per-field `Literal`, `SAFE_DEFAULTS` :242), `security/gate_helpers.py::_value_satisfies` :37 (the real comparator), `security/security_gate.py::get_effective_permissions` :891, `apply_workspace_ceiling` :234, `check_atomic_operation` :1386 (treats ASK as DENIED), `check_requires_resource` :1424. **Comparison is RANK (`allowed_level >= required_level`) via `GRANT_LEVEL_RANKS` :155 and `WORKSPACE_CEILING_LEVELS_RANKS` :180 with an exact-match fallback for unranked tokens — that fallback is the only migration seam.** Two rank tables disagree: `write_on_feature_branch` = 3.0 vs 2.5. `host_bash` sits outside both with private `_HOST_BASH_RANKS` (:321) / `_HOST_BASH_CEILING_RANKS` (:705). No per-executable concept anywhere (`per_executable|executable_allow|argv0|binary_allow|command_allowlist` = zero hits); `host_bash_tool.py:89` gates ALL commands behind one `host_bash:allow`. Refusal is free text (`"Permission denied: Tool requires {cat}:{val}, but session allows {cat}:{allowed}"`, security_gate.py:1594-1596) — no structured fields. 152 test files reference `RESOURCE_CATALOG`; verbatim refusals asserted in `tests/test_ci_read_tool.py:118`, `test_credential_resource_grain.py:141`, `test_tool_executor.py:144`. **`docs/design_permission_bins_shape.md` is gitignored (`.gitignore:219`) — a clone loses the ruling; only surviving copy is `.thoughtmachine/knowledge/project/design_permission_bins_shape.md`.** Doc's own citation index is stale (`fold_legacy_workspace_ceiling`, `_GIT_FOLD_RANKS` absent; `GIT_BREADTH_RANKS` orphaned; gate_helpers docstring cites a `tool_executor._value_satisfies` that no longer exists).


## 2026-11-05 — ## 2026-11-05 (cont.) — dev moved under me: PRs #284/#285/#2...

## 2026-11-05 (cont.) — dev moved under me: PRs #284/#285/#289/#290 MERGED; S7c-1/2/3 landed and partly obsoletes W11 item 2

**Tree now:** `dev` @ **c0cfeaf5** (was f68c6a3a at W11 start), HEAD = `dev`, `master` @ 87e4462f. My two W10 commits are IN dev: `09162b87` (W10 T1, ambient git identity) via merge `b23493a3` (PR #289), `04ee8988` (W10 T2, briefing) via merge `25840031` (PR #290). Also new: `6fb2cf9e` (PR #284, w8/p3s7c) and `c0cfeaf5` (PR #285, fix/adapt-worker-pause-event). **W10 is shipped; the "export GIT_AUTHOR_* + restart" workaround is moot from now on because the fix is what the server loads.**

**Recon delta on `docs/design-worker-lifecycle.md` §Q2C (orphan-container reaper)** — checked against the new commits:

| Q2C element | Status after S7c |
|---|---|
| (a) `status.json` carrying `owner_pid`/`owner_boot_id`/`spawned_at` | **MISSING** — zero repo hits for `owner_pid`, `owner_boot_id` |
| (b) `workers/<label>/heartbeat.json` on interval | **MISSING as a file** — zero hits; `HEARTBEAT_INTERVAL_S=30` feeds the in-memory scan only |
| (c) container labels `thoughtmachine.spawned_at` / `.instance` | **MISSING** — zero hits |
| (d) label-driven 4th entry `('orphan-workers', …)` in `_run_container_sweeps` | **MISSING** — still exactly 3 entries (exited-workspace / orphan-resource / orphan-records) |
| (e) startup pass reaping after crash-restart | **MISSING** — the new `ensure_watchdog()` in `lifespan` is a *worker-liveness* start, **not** a container sweep (easy to misread as (e)) |

`sweep_orphaned_worker_containers` **DOES NOT EXIST** (0 hits for it, `orphan-workers`, `ORPHAN_WORKER`). §Q2C's own sentence "no code path in the repository reaps a `running` container" is **still true**. So the reaper is still STILL DESIGN-ONLY — but see the duplication warning below.

**What S7c-1/2/3 actually changed (supersedes my W11 §2 reading of "announce-only"):**
- S7c-1 (`5f4259ec`) was genuinely announce-only, and deliberately left `start_stale_check` with no production caller.
- S7c-2 (`617fa5f2`) added the full ping/pong family: `Ping`/`Pong` (`KIND = "ping"` / `"pong"`), `MESSAGE_TYPES`/`ALL_KINDS`/`KINDS_BY_DIRECTION`, `ProcessWorkerRuntime.ping(timeout=PING_TIMEOUT_SECONDS) -> bool`, `worker_runtime.ping() -> Optional[bool]`, and the inbound handler (`outbox.put(Pong(nonce=Ping.from_frame(frame).nonce))`). **Note:** the table is `MESSAGE_TYPES`, not `FRAME_TYPES` (S7c-1's own message said "FRAME_TYPES" — stale name).
- S7c-3 (`0b918eb9`) added the escalation ladder **and made kill reachable**: `WorkerStaleWatchdog.tick()` now ends in `self._start_escalation(...)`, `_escalate` = ping → (maybe) cancel → (maybe) kill, `_kill` calls `handle.kill()`. It is **gated, not ungated**: no probe seam ⇒ episode ends (`no_runtime`), `answer is None` ⇒ abstain, `answer` true ⇒ take nothing, `_stop_event` checked before every rung. The AST guard was re-scoped, not deleted — the `interrupt`/`terminate_all`/`terminate_executions`/`_terminate_tracked_executions` family is still excluded module-wide, and `kill`/`cancel`/`ping` are excluded from an explicit `scan_path` name set which *includes* `_start_escalation` (spawning allowed, acting not).
- S7c also **wired it in production**, which S7c-1's message said it did not: `ensure_watchdog()` in `web_ui/backend/server.py` `lifespan` (stored on `app.state.worker_stale_watchdog`, stopped on teardown, `None` on failure) + `ensure_stale_monitor()` from `get_manager()`. `start_stale_check` (the interrupting legacy checker) is still *not* the wiring used.

**RULING FOR W12 — do NOT implement §Q2C verbatim.** Its liveness half now duplicates working code: heartbeat.json + `(boot_id,pid)` + two-strike clock would sit beside `Ping`/`Pong` and the `answer is True ⇒ take nothing` rule, and its `stop → 5s grace → remove` duplicates `_kill`. **The reaper must CALL the probe, not re-derive liveness.** Net-new and still worth building: container-side ownership evidence — `thoughtmachine.worker`/`spawned_at`/`instance` labels + a persisted `owner_boot_id` — because a label survives the owning process and the in-memory registry does not.

**Next lanes offered to Gen 58 (unblocked, no ruling yet):** (i) Q2C reaper *reduced to its net-new core* (labels + boot_id + 4th sweep tuple calling the existing probe); (ii) `git_identity` settings/PUT surface — still creation-only, existing workspaces still unrepairable via UI (Option B); (iii) bins migration step 1 (freeze `{deny,ask,allow}` + `RESOURCE_ACTIONS`), noting `docs/design_permission_bins_shape.md` is gitignored (`.gitignore:219`) so only the KB copy survives.

## 2026-11-05 — ## 2026-11-05 — Pendulum Lab inquiry CLOSED by Gen 58 ruling...

## 2026-11-05 — Pendulum Lab inquiry CLOSED by Gen 58 ruling

**Ruling:** the "invented numbers" in the Pendulum Lab case are a **confabulation / content** issue, not a delivery bug. The briefing channel is exonerated. Stop requesting the literal brief text.

**What this closes:** the standing open question I carried across three generations — "the Pendulum Lab agent has never produced the literal brief text, so its invented numbers cannot be attributed to the delivery path". It is now closed by ruling rather than by evidence, and that is a legitimate way to close it: the claim's consequence (a second workspace's agent can be shown to have invented numbers that a briefing did not contain) is a model-behaviour observation, not a defect in the channel I can fix.

**What it does NOT retract — keep these, they were independently proven:**
1. There is **no length cap** on the brief. Truncation is not a delivery mechanism.
2. The brief is delivered as the **second `role:"system"` message**, body `"Initial context: {json.dumps(...)}"`.
3. Truncation, when it happens elsewhere, causes **omission, not invention** — a truncated brief loses facts, it does not manufacture them.
4. **`reset()` destroys the brief.**
5. Changing a worker's context **stacks duplicate `"Initial context:"` blocks** in the history.

**Implication for future work:** because a brief is a system message in the history, anything that rewrites or re-orders history can silently drop or duplicate it — findings 4 and 5 are live hazards and remain open as separate items. Confabulation is now out of scope; history-mutation damage to the brief is not.

**Ticket status:** no code change, no branch, nothing to commit.

## 2026-11-05 — ## 2026-11-05 — W11 EXECUTION dispatch from Gen 58: 5 tasks,...

## 2026-11-05 — W11 EXECUTION dispatch from Gen 58: 5 tasks, status at time of writing

**Tree at dispatch:** `dev` @ c0cfeaf5 (PRs #284/#285/#289/#290 merged; my W10 T1+T2 are in dev). `master` @ 87e4462f. Gen 58 adopts my **Reduced Q2C** plan and rules the Pendulum Lab confabulation closed.

### Dispatch, verbatim scope + my status

| # | Task | Branch Gen 58 asked for | Status |
|---|---|---|---|
| 1 | Q2C Reduced: `thoughtmachine.spawned_at` + `.instance` container labels, `owner_pid`/`owner_boot_id` in `status.json`, 4th `_run_container_sweeps` tuple calling the **existing** probe, reap on two strikes. Do NOT duplicate ping/pong. | `feat/w11-orphan-labels` | **not started** |
| 2 | `git_identity` settings UI: PUT route + Workspace Settings form (Author Name / Email). | `feat/w11-git-identity-ui` | **not started** — also needs `web_ui/` frontend + a vitest run |
| 3 | Un-ignore `docs/design_permission_bins_shape.md` (`.gitignore:219`), add the file, commit. | — | **branch created** `docs/w11-bins-design-doc` @ c0cfeaf5, checked out. **Implementation BLOCKED** — worker lost its permission sidecar (see `bugs_and_fixes`, 2026-11-05 sidecar entry). Nothing edited, nothing staged, nothing committed. |
| 4 | File two tickets in `project/open_items_register.md` | — | **DONE** (`bug/permission-save-401-token`, `bug/permission-idle-injection`; both filed with a "verify before implementing" caveat because Gen 58's diagnoses are plausible but unconfirmed against code) |
| 5 | Close Pendulum Lab inquiry as confabulation, stop requesting the brief text | — | **DONE** (task_tracker entry above; five independently-proven briefing findings explicitly preserved: no length cap; brief = 2nd `role:"system"` msg `"Initial context: {json}"`; truncation omits, never invents; `reset()` destroys the brief; re-context stacks duplicate blocks) |

### Corrections I owe Gen 58 on this dispatch
- Task 1 says "add labels to container creation (`container_manager.py`)" — the real path is `infra/container_manager.py`, and the worker-container creation seam has not yet been re-confirmed (the label constant `_WORKER_LABEL` exists; the exact stamping site does not yet have a verified line).
- Task 1's "reaps if the owner is confirmed dead on two strikes" needs the *probe* to answer "owner process alive?" — but the existing `Ping`/`Pong` probe answers "is this **worker thread** alive", not "is the **owning process** alive". Those are different questions; the reaper's liveness input is `owner_boot_id`+`owner_pid` from `status.json`, and `Ping` cannot answer it. **Ruling needed before coding:** either (a) reaper abstains unless boot_id matches and pid is provably dead (`psutil`/`os.kill(pid,0)`), or (b) reaper uses Ping as a second signal. (a) is what the doc specifies; my earlier "call the probe, don't re-derive" was too glib — it is right for *worker* liveness and wrong for *owner-process* liveness.
- Task 2 is the only task touching `web_ui/` frontend, so it needs the `TMPDIR=/workspace/.tmptest vitest run <file>` path, and `python3` 3.12 + pytest 9.2.0 remains the only working interpreter.

### Hard limit restated
Gen 58 wrote "Push the branches and open PRs." **I cannot.** No shell, no `gh`, no network; `git_write push` is refused; workers have no git binary. I can create branches, stage and commit. Every push, PR and merge is his to run.

## 2026-11-07 — **Gen 60 stabilization sprint — CLOSED by operator (2026-11-...

**Gen 60 stabilization sprint — CLOSED by operator (2026-11-07).** No further work dispatched this sprint; tooling gaps move to the next wave, before any feature work.

Delivered, awaiting/undergoing merge to `dev` (`27d19459`):
- `fix/heartbeat-test-isolation` @ **`cdf26de0`** — `tests/test_worker_heartbeat.py`, +9/−1. Narrows the heartbeat assertion to events carrying the test's own `worker_name`. **Committed as hazard-narrowing, NOT as a fix for a reproduced failure** — the reported `AssertionError: 2 != 1` could not be reproduced under any configuration available to the agent (whole file 5×, test alone, `-k heartbeat` across the suite). The operator has explicitly accepted this framing and corrected the premise: the suspected `.githooks/pre-commit` is a **phantom from stale docs**, not a live hook. **Do not re-open this as "the heartbeat test was fixed"; nothing was demonstrated broken.**
- `chore/gen60-status-close` @ **`26f9a5fa`** (on top of `9b6b573a`) — `.thoughtmachine/knowledge/project/status.md`. Gen 60 close section + correction of two non-existent path citations (`agent/presenter/bridge.py` → `web_ui/backend/bridge.py`; `agent/worker/worker_thread.py` → `tools/workspace/worker_thread.py`).

Operator actions in flight: push both branches, open PRs, merge, delete `.kb-backup-gen60/` and `live_harness_findings.md` from the working tree.
- Caution on `.kb-backup-gen60/`: it is the only pre-commit snapshot of the KB taken before this sprint's edits. Safe to delete only *after* both PRs merge; if a KB edit is later judged wrong, this is the recovery copy. `live_harness_findings.md` is already mirrored as the `personal/live_harness_findings` KB domain, so that one is a duplicate and safe to remove now.

Queued for the next wave (operator-committed, in this order):
1. **`fetch` verb** — currently no way to observe remote state; only `push` exists and it is blocked by `network:banned`. Every `origin/*` claim an agent makes is last-fetch state.
2. **`git` in the `DockerCodeRunner` image** (exit 127 today) — workers cannot diff, so they report line numbers and the agent reconstructs from `git_read diff`. This is the mechanism that let two wrong paths reach a KB commit.
3. **`branch_create` does not move HEAD** — silent mis-commit source; needs either checkout-on-create or a warning.

Also stale and worth deleting with the docs pass: `docs/git_resource_execution_audit.md:43-44` and `docs/resource_execution_contract.md:83` both still describe a 279-line `.githooks/pre-commit` that does not exist. That dead description is where the phantom-hook theory came from; leaving it in place will generate the same false lead again.

## 2026-11-11 — ## Gen 65 — three tasks delivered (awaiting engineer push)

...

## Gen 65 — three tasks delivered (awaiting engineer push)

**Branch `docs/gen65-agent-worker-problems` @ a750a8cb** — consolidated agent/worker problem report, 5 files / 2822 insertions: `CONSOLIDATED.md` (659 L) + `part1.md`/`part2.md`/`part3.md` (704/669/785 L) under `.thoughtmachine/working_docs/agent-worker-problems/`, plus 2 `.gitignore` negations so the directory is actually tracked.

**Branch `fix/gen65-c5-time-budget`** (based on `dev` = b43163dc), four commits, RED before GREEN:
- `28d4dc5a` RED — 8 new contract tests failing
- `9d1c52f4` GREEN — `thoughtmachine/timebudget.py` (224 L) + rewiring of `worker_timeout.py` and `worker_thread.py` (7 sites); the `min(requested,300)` clamp is gone from `_action_join`
- `7fabda27` — one-spelling cleanup of envelope fields
- `e7cd8506` — the RED-before gate: `scripts/verify_fix.py` (685 L) + `tests/test_verify_fix.py` (457 L) + `scripts/verify_fix.md`
Evidence: **105 passed, 0 failed** across the affected suites (8 new + 21 timeout-truth + 4 join-interrupt + 60 operation-semantics + 12 adoption-at-spawn).

**Open / not done:**
1. TimeBudget is not yet propagated to container/tool paths (`docker_code_runner` 30 s default, ContainerExec, `agent/core/tool_executor.py` applies no wall clock to a tool call at all).
2. Three deferred nits: contract test uses `set(fields) >= {...}` where `==` would enforce one spelling; `worker_thread.py:6890` still has `if wait != 300.0`; rejection envelope omits `effective_timeout_seconds: None`.
3. No CI workflow file (no push/network access) — the gate ships as a script plus documented invocation.
4. Engineer must restart `web_ui/backend` for PRs #345/#349.


## 2026-11-12 — ## Gen67 — Worker capability registry, Phase 1 SHIPPED (bran...

## Gen67 — Worker capability registry, Phase 1 SHIPPED (branch `feat/gen67-capability-registry-phase1`)

**Status: implementation + tests + doc committed locally; NOT pushed (agent push is network-banned — operator must push).**

- Branch base: `fix/gen67-worker-runtime-default-process` @ 6013b00a (chosen because it already carries the 638-line design doc).
- `ad9f47de` — Phase 1 impl, 4 files, +937/−26: `tools/capability_registry.py` (new), `tests/test_capability_registry.py` (11 tests), `tests/test_capability_registry_spawn.py` (7 tests), `tools/workspace/worker_thread.py`.
- Second commit — design doc §7.4 implementation status (measured 36 implicit tools).

### What Phase 1 covers (scope ruling: doc has no phase list)
§4 frozen-at-spawn resolution + §8.2 tests 1–4. Phase 2 (§5 reattachment) is BLOCKED on the persisted instance record (ticket 3, assigned to C44). Phase 3 = §6 per-instance overrides.

### Shipped behaviour
- `CapabilityRegistry.resolve(...)` → frozen dataclass with four visible buckets: `resolved`, `excluded`, `parent_denied`, `permission_denied`, plus `describe()` audit payload. No globals/singleton/fallback to `_get_tool_registry()`. **No permission evaluation** (§7.2 ruling: registry answers "what EXISTS", footprint gate answers "what may RUN").
- `worker_thread.py`: single tool universe (`_worker_tool_universe()` — addressable by `__name__` and `tool_name()` alias) closing the two-universe silent-narrowing hazard; `_canonical_worker_tool_name()`; `_worker_granted_tool_names()` keeps registration order (pins `tests/test_ci_read_tool.py:490-511`); `_resolve_capability_registry()` cached on the instance. Both `_build_agent_config` and `_action_spawn` derive `enabled_tools` from the one frozen registry.
- Fail-loud: an unshippable declared name returns `{error, worker_name, missing_tools}` BEFORE `WorkerThread` is constructed. Blocklist/footprint denials stay SOFT with byte-identical legacy reason strings.
- `tools: []` stays permissive (now warns with resolved size) — §4.2 migration path.

### Verification (agent is the CI here; full suite not runnable)
Targeted sweep **542 passed, 1 skipped, 0 failed**; full-tree `--collect-only` = 6653 tests, 0 import errors. Two known-red onboarding-bundle tests are PRIORITIES.md sha drift, unrelated (fixed on `fix/gen67-kb-staleness-advisory` 13ab0188, not in this base).

### Known gap — do not overclaim
Nothing yet intersects `agent/config/models.py:369-402 get_filtered_tool_classes()` with the registry; `self._tool_classes` is still unread data. A widening bug in `enabled_tools` would still widen real availability. That injection consumer is the NEXT increment.

### Follow-ups filed
(a) the injection consumer above; (b) `_capability_registry` missing from `worker_runtime_process._OPTIONAL_KWARGS` → process-mode child re-resolves (correct semantics, wasted work); (c) `Worker._resolve_tool_class` + `_TOOL_REGISTRY` now have no spawn reader — a second authority with no consumer, should be retired or documented; (d) ticket-4 evidence: `TOOL_CLASSES − SIMPLIFIED_TOOL_CLASSES` is EMPTY, so fail-loud is template-rot protection rather than a live-hazard guard; (e) KB `personal/bugs_and_fixes.md` is ~92.7k tokens and needs archiving.

## 2026-11-12 — ## Gen67 — capability registry Phase 2 + two friction fixes ...

## Gen67 — capability registry Phase 2 + two friction fixes SHIPPED (branch `feat/gen67-capability-registry-phase1`, NOT pushed)

Commits on branch (base `fix/gen67-worker-runtime-default-process` @ 6013b00a):
`6013b00a` design doc → `ad9f47de` Phase 1 → `f0dbf72f` doc §7.4 → `43a8ff3e` Worker follow-up context → `41efaa93` timeout keeps read-only tools → `de7f099a` Phase 2 registry intersection.

### 1. Phase 2 — the defence-in-depth half is now real
`AgentConfig.resolved_tool_names: Optional[FrozenSet[str]]` + `get_filtered_tool_classes(allowed_names=...)` = **intersection** of `enabled_tools` and the registry's resolved set. `None` is the default and is byte-inert, so the main agent and pre-registry paths are untouched. The allowlist **only withdraws, never grants** (a class dropped by `enabled_tools` is not resurrected). Legacy `_LEGACY_TOOL_NAMES` hoisted to module scope and both filters share `_tool_matches_names()` — one matching rule, because a second canonicalisation is exactly the two-universe hazard Phase 1 removed. `worker_thread._build_agent_config` derives `enabled_tools` AND `resolved_tool_names` from the same frozen registry object so they cannot drift; registry failure → `None`. `_tool_classes` is now fed from the filtered result (kept, not deleted: `tool_classes=` kwarg and process-mode `_OPTIONAL_KWARGS` expose it). Process mode needs no serialisation work — `AgentConfig` never crosses the boundary, the child rebuilds via `_build_agent_config`. Empty intersection over non-empty `enabled_tools` logs a WARNING naming dropped tools, never raises.

### 2. `Worker(action='query')` no longer drops `context`
Rendered block `Follow-up context for this query:` prepended to the query text — one string serves direct / detached-queue / paused-resume delivery. Deliberately NOT reusing `INITIAL_CONTEXT_PREFIX` (spawn-side prune/dedupe keys on it). `worker_query` authoritative; `context['query']` dropped + reported via `context_note`. Non-carrying actions return `context_ignored` instead of dropping invisibly (incl. the error envelope). Plain-string context honoured as raw briefing via a pre-coercion capture, because `coerce_context` erases the str-vs-dict distinction.

### 3. Soft timeout keeps read-only tools
`restriction_reason == 'timeout'` → `['Respond','SummarizeTool'] + sorted(TIMEOUT_READ_ONLY_TOOLS)` where the frozenset lives in `thoughtmachine/timeout_constants.py`: CheckSystem, DirectoryTreeTool, FilePreviewTool, FileSearchTool, FileSummaryTool, GlobTool, ReadFile, git_read. Explicit not derived (state.py must not import tools/); rot protection is a TEST requiring every member to resolve to a registered tool with no write-ish `required_categories`. Excluded: KnowledgeBaseTool (read+write in one tool), Worker (declares no categories, so a category check cannot catch it — covered by an explicit exclusion-set test). token/turn/pause unchanged.

### Verification (agent is the CI)
Full suite minus the known-red onboarding file: 3755 passed (-x run) + tail 942 (test_worker*) + 727 (test_p|r|s) + 1696 (test_t|v|w) = **all green**; tests/tools 214, tests/workspace 119, capability+tool_registry 49, timeout cluster 161. Only red: `tests/test_onboarding_bundle_contract.py` PRIORITIES/HANDOFF sha drift (fixed by `fix/gen67-kb-staleness-advisory` 13ab0188, not in this base). A stale pin `tests/test_state_pause_restriction.py:95` (timeout ⇒ Respond only) was found by review and updated, not deleted.

### Still open
(a) operator must push the branch; (b) `worker_runtime_process._OPTIONAL_KWARGS` still re-resolves the registry in the child (correct, extra work); (c) `Worker._resolve_tool_class` + `_TOOL_REGISTRY` remain a second authority with no spawn reader; (d) agent.py reads `config.resolved_tool_names` by plain attribute access — a `MagicMock`/`SimpleNamespace` fake config would narrow-to-nothing or AttributeError; switch to `getattr(...,None)` if a fake ever bites; (e) KB files still oversized (bugs_and_fixes ~93k, task_tracker ~27k).

## 2026-11-12 — ## Gen68 shipped (branch `feat/gen67-capability-registry-pha...

## Gen68 shipped (branch `feat/gen67-capability-registry-phase1`, HEAD `eeda71dd`, NOT PUSHED — network banned, operator must push)

- `59797751` **fix(state): timeout grants a write-only escape hatch, not read tools** — reverts `41efaa93` as a `Reverts:` trailer (no revert verb exists in git_write, and the replacement differs: the hatch is added on top). `TIMEOUT_READ_ONLY_TOOLS` → `TIMEOUT_WRITE_ESCAPE_TOOLS = frozenset({'WorkingDocument'})`. Rationale: soft timeout is RESOURCE MANAGEMENT, not salvage — read tools let a timed-out worker keep investigating, defeating yield+compact; but Respond-only summarises away detail it cannot re-derive, so the hatch is the OPPOSITE of a read tool: a WRITE-only dump of verbatim working memory. `WorkingDocument` resolves `['filesystem:write']` via `get_required_categories()`, so it stays subject to the footprint/permission gate — the allow-list narrows what may be CALLED, it never grants a permission. Literal stays explicit (state.py must not import tools/); rot covered by tests. CRITICAL warning now derives from `get_allowed_tools()` via new `describe_allowed_tools()`, so prose can never contradict the gate again. token/turn/pause/unknown unchanged. Verified 98 passed in cluster; full tests/ 3720 passed, 60 skipped, 1 known-red.
- `eeda71dd` **fix(ui): a config-only apply must not claim permissions were updated** — `ConfigPanel.handleApply()` PUT the permission sidecar unconditionally; that PUT is what makes the backend emit "Your permissions have been updated" (`session_routes.py:495 _notify_permissions_changed`). Gated on `permsDirty`. Not a copy fix — `WorkspaceDetailPage.jsx:620` is a genuine permission summary and was left alone; the real permission path still fires its notice. New vitest pins it. 11/11 passed.
- `43a8ff3e` (earlier) worker follow-up `context` briefings — already shipped, not redone.

### Open follow-ups
- (a) **Operator push** — blocked for the agent (network banned). Branch has 2 new commits.
- (b) `worker_runtime_process._OPTIONAL_KWARGS` re-resolves the registry in the child process — duplicate resolution.
- (c) `Worker._resolve_tool_class` / `_TOOL_REGISTRY` is a SECOND tool authority with no spawn-time reader.
- (d) `agent/core/agent.py` reads `config.resolved_tool_names` by plain attribute access → a MagicMock/SimpleNamespace fake config narrows-to-nothing or AttributeErrors. One-line hedge: `getattr(..., None)`.
- (e) Out-of-scope copy smell: `ConfigPanel.jsx:1528` shows 'Provider credentials updated' as the idle-state label when nothing is dirty.
- (f) Known-red `tests/test_onboarding_bundle_contract.py::test_checked_in_handoff_matches_fresh_generation` (PRIORITIES/HANDOFF sha drift) — fixed only by `fix/gen67-kb-staleness-advisory` 13ab0188, not in this base.
- (g) KB housekeeping: `bugs_and_fixes.md` ~94k tokens, `task_tracker.md` ~29k — both need archiving.

## 2026-11-13 — C9 RECON COMPLETE (read-only, worker-run, 200s, timed out bu...

C9 RECON COMPLETE (read-only, worker-run, 200s, timed out but report full). Key results for Capability Registry Phase 2:
- **No workspace "type" concept exists.** The production concept is `purpose`: `agent/config/workspace_purpose.py:20 WORKSPACE_PURPOSES = ["coding","research","general"]`; `PURPOSE_PRESETS` at :25 with `{"default_permissions":{...},"risk_settings":{...}}` per purpose (coding: git=ask, host_bash=banned, network=ask, filesystem=write; research: git=read, filesystem=read; general: `{}` = catalog defaults). Presets are **create-time seeding only** — `apply_purpose_preset` writes config.json and the gate only ever reads config.json, so changing `purpose` later does NOT re-derive a ceiling, and an unknown purpose silently degrades to `general` (the *least* restrictive).
- **Ceiling owner:** `thoughtmachine/permission_store.py:293 workspace_ceiling()`; vocabulary `security/resource_catalog.py:49-60 WORKSPACE_CEILING_VOCAB` (git banned|ask|read|write_on_feature_branch|write, etc.); ranks `:62-75 GRANT_LEVEL_RANKS` banned 0 < read 1 < ask 2 < write 3 < outbound 3.5 < full 4.
- **Intersection is enforced in one place:** `security/security_gate.py:234 apply_workspace_ceiling(workspace_permissions, session_permissions)` — per-resource `if ceiling_rank < session_rank: cap`, host_bash on its own scale (:322-359), funnel `:426 cap()` → `:1008 get_effective_permissions` (ceiling applied BEFORE the workspace-capability merge). Live enforcement per tool call at `agent/core/tool_executor.py:539-691` ("workspace ceiling is the ONLY grant authority", live perms re-read from disk).
- **Bypasses found (real, quoted):** (1) `ci` ceiling is a **NO-OP** — `security_gate.py:205-210` says so in its own comment; (2) unknown ceiling *value* is fail-OPEN (never coerced) at :264-272/:385-389; (3) rank-4 `full`/`outbound` = unlimited; (4) absent key = no ceiling (deny must be written `banned`); (5) `docker` accepted as alias of `container`; (6) `apply_workspace_ceiling` is a pure dict reduction — fail-closed protection against an empty ceiling lives ONLY in the disk-mode wrapper `:972-990`; (7) purpose fallback widens instead of narrowing.
- **Caution:** worker flagged its own weak spots — security_gate.py:180-420 quotes came from an earlier verbatim read that was summarised in the final pass, and the empty-ceiling raise block line range (:976-990) is an approximate offset. Verify those exact lines before writing them into a design note. `web_ui/backend/bridge.py` call site was only inferred from tests, not read.
STATUS: C9 recon delivered; not yet reviewed by Infra 64.

## 2026-11-13 — C62 LANDED LOCALLY (commit `ac6698bb` on `feat/c62-process-m...

C62 LANDED LOCALLY (commit `ac6698bb` on `feat/c62-process-mode`, cut from `89f93c1d`; NOT pushed — push is network-banned, and `git_write` has no merge op, so landing is a host action).
- `tools/workspace/worker_runtime.py:83 DEFAULT_RUNTIME_MODE = MODE_PROCESS` (was MODE_THREAD). Comments that claimed thread was the shipped default corrected in worker_runtime.py (4 sites) and scripts/prove_worker_pid.py (3 docstrings).
- 6 red tests were ALL stale-default, 0 real breaks; fixed by **binding** to `DEFAULT_RUNTIME_MODE`/`resolve_runtime_mode()`, never by swapping the literal. Renamed: `test_the_default_spawn_path_is_thread_mode` → `..._resolves_the_default_mode`, `test_an_absent_flag_means_thread` → `..._means_the_default`.
- Green both flag states: test_worker_is_a_real_process 3/3, test_worker_process_e2e 3/3, test_worker_runtime_protocol 147/147, test_worker_runtime_seam 41/41.
- **OS-level proof (finally):** default (flag unset) spawn → child PID 25, `/proc/25/status PPid: 21`, `State: S`, `NSpid: 25` (same PID ns); `/proc/21/task/21/children = "24 25"` (worker child + multiprocessing resource_tracker); `ps -eo` row `25 21 Sl ... spawn_main ... --multiprocessing-fork`. Child is alive and sleeping AFTER the reply, until close(). Lazy spawn confirmed: no child exists at spawn, only at first dispatch.
- `prove_worker_pid.py` with flag unset prints: layer 2 `worker body PID 22`, `resolved mode 'process'`, verdict "the shipped default ... resolves 'process' and the worker body runs in another OS process (PID 22 != parent PID 20)".
OPEN, needs decision:
- **C62b candidate:** `worker_thread.py:7007 thread.start()` is unconditional, so a real in-process `WorkerThread` is started for every spawn even though dispatch goes to the child (`dispatch_query` is mode-aware). Whether that started-but-unserved body does work in production is UNPROVEN (the e2e harness uses `_FakeThread` whose `start()` only sets a flag). Options: gate `thread.start()` on `handle.mode == MODE_THREAD`, or measure first.
- **C62c candidate:** `prove_worker_pid.py` layer 2 (the shipped default) reports `hello=None process=None parent PID=None pid namespace=None`, while layer 4 (explicit process) fills them all. The proof for the DEFAULT is materially thinner than the proof for the flagged path — fix so the default's evidence is as strong as layer 4's.
- **C65 (filed by operator):** `ci` ceiling is a NO-OP — `security_gate.py:205-210` documents that `ci` is absent from the table and `apply_workspace_ceiling` silently `continue`s past it, so `ci: "banned"` caps nothing.
RETRACTION worth remembering: the "flaky child handshake" (WorkerRuntimeLost 30s, then a 200s hang with no output) was **my probe's fault** — no `if __name__ == "__main__":` guard under the `spawn` start method meant the child re-imported the probe module and died in bootstrap. Not a production regression.

## 2026-11-14 — ## 2026-xx — NEW TASK: audit of test scaffolding + security/...

## 2026-xx — NEW TASK: audit of test scaffolding + security/trust boundary (in progress)

Operator request: deep dive into the **testing scaffolding system** (~7k tests). Questions: *what design-pass contract do the tests enforce? how are security / permission model / host_port model enforced by tests?* They are reviewing the **security + trust boundary** of the machine and want the **history of design passes** (KB has historic info), **which docs** came out, **which contracts** came out. "Most important is all security and trust boundary stuff." Deliverable: a doc that fills over time, "maybe 50kB", no hurry.

**Deliverable:** `docs/audit-test-scaffolding-trust-boundary.md` (branch `feat/c13-restart-in-place`).

**Section plan:** §00 how to read / method; §01 history of design passes (pass → doc → contract → test that pins it); §02 scaffolding map (tree, conftest chain, fixtures, markers, collection, count reconciliation, CI gates, custom harnesses); §03 trust boundary as designed; §04 trust boundary as tested (the core); §05 anti-vacuity machinery (mutation-smoke, collected-count floors, AST scans); §06 enforcement gaps (no test / wrong assertion / stale); §07 recommendations; §08 evidence index.

**Phase log:** P1 scaffolding map (=§02) + count anchor — dispatched.

**Ground truth already established by Main (do not re-derive):**
- `docs/` has 78 tracked files; the design-doc corpus is real (`design-*.md` ×12, `design_*.md`, `docs/architecture/`, `docs/security_layer.md`, `docs/host-port.md`, `docs/CAPABILITIES.md`, `docs/CONTROL_PLANE.md`, `docs/container_record_design.md`, `docs/resource_execution_contract.md`, `docs/workspace_isolation_matrix.md`, `docs/design-auth-boundary.md`, `docs/design-auth-layer.md`).
- `docs/testing/test_inventory.md` exists but is **stale**: claims 52 files / 752 tests, 0 markers, "no `[tool.pytest.ini_options]`", 23 collection errors from missing deps. Contradicted by known-current `pyproject.toml:51-58` pytest config → treat as an ancient artifact, cite as such.
- `docs/testing/ci_process.md` is **current and strong**: 4 workflows (`cross-platform-smoke`, `platform-matrix`, `python-version-matrix`, `first_start_ci`); advisory jobs listed; every pytest job in platform-matrix first runs `scripts/ci_assert_collected.py --expected <N>` as a collection floor; `linux-install-smoke` real path; macOS gated by launcher only; Windows import-smoke + 4-file thin slice; `web-ui-frontend-suite` now blocking (vitest).
- `KB project/security_architecture.md` holds the **four-boundary model** (container boundary / permission layer disk-purity / envelope / tool-call dispatch) + the Gen-48 PaginateTool "authority laundering" incident + a 2026-06-09 security audit with 11 findings marked Open (network defaults to `write`; no validation of frontend session_permissions; ask-fallback ALLOWS instead of denies; default_policy allow; workspace_id resolution bypass; two WorkspaceCapabilities models).
- `KB project/design_container_trust_contract.md` gives the **session↔container trust rule** and an explicit per-rule enforcement status: call-time comparison enforced; **create-time `intent_snapshot` envelope NOT compared**; refusal covers only network/mount/restart/user/hardening — `mem_limit`, `cpu_quota`, `oom_score_adj` never compared. Open work: Wave 4a, Wave 4b (session scoping on list/status), Pass 3 (bins funnel).
- `KB project/machine_history_and_vision.md` is the **incident-ordered** history (Gen 48 Paginate, Gen 49 host port, git hook asymmetry, denial attribution, one clock/C61, memory). Named tests already known: `tests/security/test_git_hardening.py`, `tests/security/test_denial_layer_attribution.py`, `tests/test_tool_import_declaration_match.py`, `tests/test_onboarding_bundle_contract.py`.
- `KB project/test_contract_diagnosis_2026-09.md` is a **worked example of a test pinning the wrong contract** (two test files mutually exclusive over container `user=`; resolved in favour of production `host_user() or "0:0"`).
- open design passes named in KB: `run_design_pass` (Run primitive, DRAFT), `m1_design_pass`, `gui_container_panel_design_pass`, `design_permission_bins_shape`, `design_permission_facts_ownership`, `design_permission_model_intent_vs_domain`, `design_layers_and_truth_ownership`, `design_intent_state_divergence_family`, `design_container_lifecycle_contract`, `design_resource_contract`, `design_credential_resource`, `design_container_envelope`, `design_streaming_canonical_ir`, `design-process-isolation`, `design-interruptible-tool-calls`, `design-auth-boundary`/`design-auth-layer`, `design-concurrency-and-affinity`, `design-c44-worker-state-reattachment`, `design-worker-dispatch-fence`, `design_params`.
- Prior accepted audit: `docs/audit-pause-stop-timeout.md` (1625 lines, 7 sections) — the pause/stop/timeout defect register D1–D37; reuse its verified facts, do not re-audit that seam.

## 2026-11-14 — ## AUDIT PROGRESS — docs/audit-test-scaffolding-trust-bounda...

## AUDIT PROGRESS — docs/audit-test-scaffolding-trust-boundary.md (branch feat/c13-restart-in-place)

**File state:** ~1132 lines. Sections written: header (line 1-11), §02 scaffolding (lines ~12-395), §01 design passes (~396-695), §03 as-designed (~697-900), §04 preamble + 04a permission/grains/ceiling/ask (~904-1132). Remaining: 04b, 04c, 04d, §05 anti-vacuity, §06 gaps, §07 recs, §08 evidence index, §00 + index/status assembler.
**Append rule each dispatch follows:** append at END of file, start with `## §0N — Title`; never reorder; never edit the index (a final assembler pass fixes the index + line-3 status, which still falsely says only §02 written).

**VERIFIED BY MAIN (direct read, safe to quote as fact):**
- `pyproject.toml:51-58` has `[tool.pytest.ini_options]` with `testpaths = ["tests", "web_ui/backend/tests"]`, markers slow/integration/docker/e2e, **no addopts, no strict-markers, no asyncio_mode**. ⇒ `docs/testing/ci_process.md`'s claim that `web_ui/backend/tests` is "outside the main testpaths" is FALSE; and `docs/testing/test_inventory.md` ("no ini_options", 752 tests) is ancient.
- Root `conftest.py` exists (~190 lines) and installs `@pytest.fixture(scope="session", autouse=True) _trust_the_in_process_asgi_harness` which sets `auth_boundary.TRUST_TEST_HARNESS = True` **for every test in the process**, plus a `sys.meta_path` `_TrustRestoringFinder` for exactly `web_ui.backend.auth_boundary` that re-applies the value after every `sys.modules` purge, and `_remembering()` so a test that flips it off is honoured on re-import. Its own docstring says it is pinned by `web_ui/backend/tests/test_auth_boundary.py::test_a_freshly_imported_boundary_carries_the_suite_trust_value`. **This is the audit's central finding: ~7200 app-level tests run behind a process-wide auth allowance.**
- `security/resource_catalog.py` is the canonical permission authority. **9 resources**: `git, filesystem, container, network, mcp, host_bash, ci, credential, visual`. Session-grant vocabularies per key (git: banned/ask/read/write/write_on_feature_branch; filesystem: banned/ask/read/write; container: True|False only; network: banned/ask/write/outbound; mcp: banned/connect/full; host_bash: banned/ask/allow; ci: banned/read; credential: banned/read/use; visual: banned/ask/view).
- **Two rank tables, deliberately different orderings:** `GRANT_LEVEL_RANKS` = banned0 < read1 < ask2 < view2.5 < write3 == write_on_feature_branch3 == use3 < outbound3.5 < full4. `WORKSPACE_CEILING_LEVELS_RANKS` = banned0 < read1==connect1==none1 < ask2 < view2.5==write_on_feature_branch2.5 < write3 < outbound4==full4. ⇒ **`read` ranks BELOW `ask`**; the classic 5-level lattice `banned<ask<read<write<full` in KB `security_architecture` (2026-06-06) is dead and that doc still sits in the 7-file onboarding set (`docs/KB_POLICY.md:131-137`).
- Kit docstring internal drift: the module-level docstring's rank listing omits `view`, while the comment immediately above the dict includes it — the dict has `view: 2.5`.
- Admitted fail-opens in that module: a ceiling level outside a key's vocabulary is "ignored fail-open by the gate (never coerced)"; a stray `full` ceiling ranks 4.0 = unlimited.
- `coerce_resource_permissions` drops unknown keys / invalid values warn-only; `container` rejects `0`/`1` via an isinstance bool check.

**WORKER FINDINGS AWAITING VERIFICATION (carry into §06, verify before asserting):**
- `ci` is missing from `_WORKSPACE_RESOURCE_MAP` in `security/security_gate.py`, so a `ci` ceiling is a silent no-op; a code comment allegedly calls it a "KNOWN, pre-existing defect"; and §04a found **no test applies a ceiling to `ci` anywhere**.
- `tests/security/test_denial_layer_attribution.py` allegedly hand-builds `_CeilingAnnotatedDict` (at `:110`) so `security_gate.py:703 _annotate_ceiling_changes` never executes — i.e. 30 tests pin the *message* while the *choice of denying layer* is untested.
- `_pending_security_requests` is a process-global `request_id → Queue` map (`thoughtmachine/security.py:48`, `:296`) with no session identity in the key; cross-session isolation is a separate registry in `web_ui/backend/server.py:170-210`; `session_id` is carried at `security_gate.py:1744-1760` and never read.
- `tests/test_worker_permission_grant_immediate.py` is the most load-bearing §04 file (`TestDeclaredFootprintCap :253`, `TestWideningAudit :321`, `TestCeilingStillWins :456`) — the only place a per-call disk re-resolution is actually driven.
- `tests/security/test_gate_import_order.py:134` is the only test asserting both a derivation (`boundary == max rank over a set`) and the literal (`== 2`) — the pattern §07 should recommend.
- `tests/test_ask_permission.py` still carries a legacy profile shape (`system`/`execution` keys) in `PROFILE_GIT_ASK` ⇒ stale in two ways.
- §01 register: 27 passes across 4 eras; only **8 test files in the whole tree name a design doc**; no era-1/era-2 permission doc is cited by any test. Corpus: `.thoughtmachine/knowledge/*`; `docs/KB_POLICY.md:22` "The KB is the source. `docs/` is the publication."; 17 of 20 `docs/*design*.md` share mtime 2026-11-14 00:23 so `docs/` rows are undated.

**PHASE LOG:** P1 §02 done (collected 7199 / static 6202 / 534 files / backend 305 / vitest 781; 6894+305=7199; +997 from 271 parametrize; CI floor 3827 = 53% of suite). P2 §01 done (27 passes). P3 §03 done (16 refusal surfaces; 3 senses of fail-closed). P4a §04a done (10 rules, classes B/H/P/S/T).
**Dispatch params that work:** `worker_name=default`, `force=True`, `timeout_seconds=480`, purpose reviewing/researching, style precise. Real runtimes 378–498s; token_usage 43k–101k. Workers DO hard-timeout at ~498s → always say "append what you have rather than holding it", and expect `status: timeout` with usable content.

## 2026-11-14 — ### C73 — worker namespace isolation: CODE COMPLETE, committ...

### C73 — worker namespace isolation: CODE COMPLETE, committed `bf10c56d` on `fix/c73-worker-namespace` (worktree `.worktrees/c73`), NOT pushed

Built on `origin/dev` `c22b9f3f`. One commit, 11 files, +746/-99.
- `WorkerRegistry.worker_dir(workspace_dir, session_id, worker_name, instance_id)` in `tools/workspace/worker_registry.py` is now the single path authority: `<ws>/workers/<session>/<label>`, `_safe_label()` sanitisation (never escapes `workers/`), legacy `<ws>/workers/<label>` fallback when the session id is unusable. Both write sites (`worker_thread.py:~1553` and the force-spawn `context.json` unlink at `:~7019`) rewired; the ~15 readers already consumed `self._worker_dir` by handle.
- Bridge (`web_ui/backend/bridge.py`): `_worker_bus_subs` keys session-qualified (`"<session>:<label>"`), 5 duplicated **fail-open** guards replaced by one deny-by-default `_event_belongs_to_this_session()` (no session id on the event ⇒ dropped), `session_id` added to the forwarded envelope so the frontend `SessionTab.jsx` guard stops being inert. `WorkerBusAdapter._publish` + the `state` setter now stamp session id in payload *and* metadata; emitter audit found every WORKER_* publisher stamped (some only via `_publish_global_event`).
- `_load_worker_contexts()` (6th scanner, previously flat `iterdir()`, never descended) fixed: own-session + legacy layout only, with an **own-session-wins** two-pass ordering so an in-place upgrade cannot resume a stale pre-ticket transcript. (Reviewer catch: keyed by bare worker name, so without the session filter it would have leaked another session's transcript into `resume_worker()` — a new leak created by the namespacing itself.)
- Tests: 22 in `tests/test_worker_namespace.py` (new) + 13 migrated test-helper sites in 5 modules; 108 passed across the 10 affected files. Two fixes proven by tests that fail pre-fix.
- Deferred: 5 web_ui scanners still use a duplicated ad-hoc "a dir containing a subdir is a session dir" heuristic (`workspace_routes.py:1309/1415/1622/1823/1955`, `health_routes.py:55`). Pre-existing, would misread a legacy worker dir that has an `attachments/` subdir; consolidating into `infra.container_manager.iter_persisted_workers` would kill the class.
- Next: push + PR (needs host — no fetch/push-to-PR path from the agent branch), then CI.

## 2026-11-14 — ### Red "matrix failures" on dev (gen68e) — BOTH ALREADY FIX...

### Red "matrix failures" on dev (gen68e) — BOTH ALREADY FIXED; the CI leg tested an older SHA

Reported: `_fence_epoch` AttributeError in `test_detach_cancels_an_in_flight_sleep`, and tracked-but-ignored `docs/design-worker-process-substrate.md`. Measured at `dev` = `3eef2b56`: **both green, neither reproducible. No code changed.**

- Both were fixed by `a3fc5ef1`: `tests/test_sleep_tool.py:151` `worker._fence_epoch = 3`, and `.gitignore:446` (last line) `!docs/design-worker-process-substrate.md`. `tests/test_sleep_tool.py` = 13 passed.
- The docs assertion is invisible locally because `tests/test_gitignore_docs_tracking.py::test_no_tracked_docs_file_is_ignore_matched` **skips** without a git binary. Emulated it: `git_read ls_tree HEAD recursive docs` → 75 tracked files, then both the indexer's own `load_gitignore_spec()` (plain `PathSpec('gitwildmatch')`, 477 folded patterns incl. nested `.gitignore`) **and** `pathspec.GitIgnoreSpec` (236 root patterns), testing `docs/x.md` and `/docs/x.md` → **0 hidden** in all four combinations.
- **Falsification:** delete only line 446 and re-evaluate → hidden count = 1, exactly `docs/design-worker-process-substrate.md`. The harness has teeth; the current tree is the fixed one.
- Conclusion: the red run tested a checkout older than `3eef2b56`. Next step is identifying the SHA CI tested, not changing code. Branch `fix/matrix-failures` carries zero commits vs dev; worktree `.worktrees/matrix` is deletable.
- Correction to my earlier note: `load_gitignore_spec()` no longer returns None in-container — it returns a real `PathSpec`; only the missing `git` binary gates that test. It returns None only if `check_rag_dependencies()` has not populated `DEPENDENCIES['pathspec']`.

## 2026-11-16 — ## Filed by the agent, Gen 68 — verification debt found duri...

## Filed by the agent, Gen 68 — verification debt found during the onboarding audit (Boring Sprint candidates)

**Numbering note:** the operator asked for C12/C13/C14, but **all three are taken** — C12 is the archived `cancellation.interrupt()` sticky-fallback trap, C13 is Persistent Container Timeout Self-Healing, C14 is `visual_tool.py` missing cancellation reporting. `project/PRIORITIES.md`'s own maximum is C69, but the wider KB already carries C71 and C73 (committed, `bf10c56d`), so **the next free number is C74**. These four should be pasted into PRIORITIES.md by the operator — the KB tool refuses `domain=PRIORITIES` (whitelist: bugs_and_fixes, development_guides, lessons_learned, roadmap, system_architecture, task_tracker), even though the file exists.

- **C74: `tools/mcp_client.py` bypasses the host-port chokepoint.** **Open.** File only. The module says so itself at `tools/mcp_client.py:226-240` — "DO NOT MIGRATE YET … bypasses the thoughtmachine/host_port.py chokepoint" — so the kill switch does not cover it. ~11 other `import subprocess` sites are unadjudicated. **Never write "the host port is the only module permitted to import subprocess"**: false today. Related to C35, which assumes an answer this does not support.

- **C75: the AST no-tool-wrapping guard is parked, not enforced.** **Open.** File only. `.thoughtmachine/working_docs/tool_no_wrapping_guard.py` exists; `tests/test_tool_no_wrapping.py` does **not**, so the CI enforcement asserted in several places has never run. 13 open violations on the current tree, and 3 of the guard's own 4 tests fail on an untouched checkout, so it cannot simply be switched on. Decide: fix the violations and wire the test, or delete the claim from every document that makes it.

- **C76: `TRUST_TEST_HARNESS` is enabled for the entire test suite.** **Open.** Session-scoped autouse fixture (`conftest.py:151-170`) plus a `sys.meta_path` finder (`:119-141`, restoring the flag across reloads) turns the trust gate ON for every test, so permission tests run against the open gate they are meant to prove closed. Every green trust/permission result is suspect until narrowed. Narrowing will likely turn green tests red — that is information, not breakage.

- **C77: `web_ui/backend/tests/test_bridge_dedup.py` poisons `sys.modules` at collection time.** **Open.** It stubs `sys.modules['tools.workspace.worker']` while importing the bridge, so a later test in the same process inherits a bridge bound to a fake resolver (observed: a real-bridge test silently became `skip` in every mixed run — 20 passed + 1 skipped — and 21 passed once the importing test repaired the module). Worked around inside `tests/test_worker_event_forwarding.py`; the root cause will bite the next test that needs the real bridge.

Recorded but not filed: required-vs-advisory CI status is not determinable from the repository (branch protection is server-side; in-repo KB contradicts itself — `operator_observations.md:314` vs `working_agreements.md:127`); and `contract-gate.yml` has no `push` trigger, so direct pushes to `dev` skip the contract gate entirely.

## 2026-11-16 — ## C78 + C79 — filed by the agent, Gen 68 (operator-requeste...

## C78 + C79 — filed by the agent, Gen 68 (operator-requested; Boring Sprint). PRIORITIES.md is not writable via the KB tool, so these are here and need pasting across.

- **C78 — the preflight prints `FAIL` for things that do not block, and `dev` has two different port probes that disagree by design.** **Open.** Evidence: `start_thoughtmachine.sh` runs `python3 -m thoughtmachine.doctor || true` under a source comment saying "informational; failures do not block startup", and `thoughtmachine/doctor.py:197-201` emits `{"status": "FAIL", "fix": "free port 8000 (stop the process using it)"}` for a busy port. That table renders a bare `FAIL` with an imperative remedy and NO indication it is advisory; the exit status is discarded by `|| true`. Meanwhile `web_ui/backend/server.py:917-926` logs the vault line at WARNING, which is correctly labelled. The trap: the blocking path prints `FAILED: <detail>.` (with the D) and exits 1, the informational path prints `FAIL`. Operators read `FAIL` then a successful boot and conclude the machine lied. It did not lie — it used the same word for two different severities.
  Second half, the deeper defect: the two probes answer different questions. `thoughtmachine/doctor.py:79-88` `_port_free()` does a real `socket.bind(("127.0.0.1", port))` with **no SO_REUSEADDR and no retry**, so a TCP `TIME_WAIT` row (state `06`) fails it. `scripts/doctor_checks.py:142-196` `check_port_free()` parses `ss -ltn`, which shows **LISTEN only** (state `0A`) — so `TIME_WAIT` is structurally invisible to it, not "cleared by the time we get there". Consequence: `[4/8] Ports ... ok` would print even under a permanent `TIME_WAIT`, so nobody should read it as evidence the port became free. The boot itself is fine because uvicorn binds via asyncio `loop.create_server`, which sets `SO_REUSEADDR` on POSIX.
  Fix direction: one probe, one truth (have `doctor.py` call `doctor_checks.check_port_free`), and reserve the token `FAIL` for blocking checks — the advisory table should say `WARN`/`ADVISORY` or carry a header saying it does not block startup. Also `check_port_free` returns `ok: False, detail: "Neither ss nor lsof is available - cannot verify port N"` (`scripts/doctor_checks.py:161-166`), i.e. "cannot verify" reaches the launcher as a hard port-in-use failure — same fatal exit, different reason.

- **C79 — `git_allow_worktree_commits` is an undeclared config key that a security gate depends on.** **Open.** Live vault check reports it as a warning: "Field `git_allow_worktree_commits` in `agent_config.json` is not declared in the schema manifest; it will not be validated or repaired", with the remedy "remove the field or declare it in the schema manifest". **Do not take that remedy blindly** — this key is load-bearing: it is what makes `git_write commit` usable from a linked worktree at all, which is the only way commits landed this session (`41ed0f0f`, `4f649182`). Removing it silently re-breaks the worktree commit flow; leaving it undeclared means it is never validated and can drift into any value unnoticed. A security-relevant switch that exists outside the schema is exactly the C56 class of hole. Fix: declare it in the manifest with an explicit type and default, and surface it in the config docs.

  Vault truth as measured (for whoever picks this up): status `warnings`, **3** warnings, **0** pending repairs, `repairs_available: 51` from the *vault_repair* engine. The three warnings are: (a) `providers.json` seeded file modified after bootstrap (expected — locally customised), (b) the `git_allow_worktree_commits` key above, (c) unknown file `config_audit.jsonl`. Note the two engines disagree in shape by design: `VaultDriftChecker` (used by the backend lifespan line and by `CheckSystem vault_status`) reports `pending_repairs`/`warnings`, while `thoughtmachine.vault_repair` reports `by_classification` and a `repairs_available` count. Quote whichever engine's number you mean, or the counts will look contradictory.

## 2026-11-16 — **C76 (TRUST_TEST_HARNESS suite-wide) — spawn 1 MEASURED, sp...

**C76 (TRUST_TEST_HARNESS suite-wide) — spawn 1 MEASURED, spawn 2 not started.** Worktree `.worktrees/c76-trust-harness` @ `544bd407`; `measurement.md` untracked, conftest.py restored and byte-identical (sha256 `a8c194c0…`). Verdict: S2 = 1 failure (B, harness self-test); S3 = 42 failures (A: 6, B: 36) all one mechanism (TestClient peer `testclient` no longer exempt → 26× HTTP 401, 16× WebSocketDisconnect). A-list: 5× `tests/integration/test_bind_workspace_authority.py` (`:156,:201,:238,:362,:405`) + `tests/test_container_record_user_action_routes.py::test_permission_denied_403_audited`. **Next (spawn 2)**: add explicit opt-IN modelled on `web_ui/backend/tests/test_auth_boundary.py:161-167`, gate 37 B-class tests, rewrite the 6 A-class to assert the closed gate. NOTE: `tests/test_auth_boundary.py` does not exist — it is `web_ui/backend/tests/test_auth_boundary.py`; all briefs/ticks must be corrected.
**doc-rot-sweep** branch + worktree exist (`544bd407`), scope locked, awaiting dispatch decision (mine vs operator's — avoid double-editing the same worktree).
**C81** closed stale w/ Phase-2 evidence; ticket file edit (`ticket-worktree-syspath-hardcode.md` → CLOSED) folded into doc-rot sweep if tracked.

