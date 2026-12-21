# Entry-policy N+1 — Engineering report: the two-axis grant, from 276 regressions to 3 failures

Dated 2026-12-21 (UTC 14:00–15:30). Pinned to `feat/entry-policy-n1` = `909a8a87`, base `dev` = `f7e44ceb`. Author: main agent (orchestrator) over worker-executed receipts. Delivery rule in force: this report is the artifact; the chat message carries only its path.

**How to read this.** Every claim names its instrument. Anything not re-executed through the channel that originally failed is marked NOT VERIFIED — that is a to-do, not a caveat.

## 1. What the branch does

The stored session grant changed shape from a flat scalar `level` to an entry map — `{resource: {entry: policy}}`, where the VALUE IS THE POLICY STRING itself (one of `deny|ask|allow`, `ENTRY_POLICIES` at `security/resource_catalog.py:220`), an ABSENT entry means deny, and no entry map carries a `level` (the `{level, policy}` two-axis pair is the LEGACY shape, read only through `LEGACY_ENTRY_EXPANSION`) — e.g. `{"git": {"read": "allow", "commit_on_feature_branches": "allow", "commit_all_branches": "allow", "push": "deny"}}` (`normalize_session_grant`, `security/resource_catalog.py:582`, returns `{entry: policy}` and is THE single reader of a stored grant; consumers read `.get(entry, "deny")`, e.g. `tools/git_info_tool.py:2021`) — so that "allowed" and "denied" stop being spelled by a single token. This branch (`git_read log`, `git status`: clean) is **24 commits** since `dev` = `f7e44ceb`, of which **23 are after `8d3576c2`**. The rounds are: 12 code commits (the defect board, §3), 11 test-migration commits, and `8d3576c2` itself as the first step. `origin/feat/entry-policy-n1` does not exist (`git_read rev_parse` returns "unknown revision"), so **nothing is pushed and no PR body exists yet**.

## 2. Test evidence, in the order it happened

Every line below is a real pytest run recorded on disk; the summary files live under `.thoughtmachine/tmp/` in the workspace root, full logs in the worktree.

| Run | HEAD | Instrument | Result | Artifact |
|---|---|---|---|---|
| Sharded sweep (22 shards, 760 files) | not cited in the summary line | per-shard `pytest tests -q` | **276 failed** / 12303 passed / 87 skipped / 6 xfailed; 276 distinct ids across 67 files; 0 pytest errors | n1-sweep-summary.md |
| Same 67 files on the base | `dev` = `f7e44ceb` | one `pytest` over that file list | **0 failed** — all 276 are REGRESSION, none pre-existing | n1-sweep-baseline.md |
| Sweep 2 (full) | `dca4ad12` | `PYTHONPATH=$PWD python3 -m pytest tests -q -p no:warnings --tb=no -rf` | 46 failed / 13083 passed / 87 skipped / 1 xfailed / 17 subtests passed in 719.76 s | n1-sweep2-summary.md; n1-sweep2-full.txt (line 424) |
| **Sweep 3 (FINAL)** | **`909a8a87`**, tree clean | same command, container `n1-sweep3` (`2db7736d…ddc4a`), launched 15:15:42 UTC, finished 15:27:42 UTC | **3 failed** / 13126 passed / 87 skipped / 1 xfailed / 17 subtests passed in 719.80 s | n1-sweep3-summary.md; n1-sweep3-full.txt (line 384) |
| Isolation re-run | `909a8a87` | the 2 failing files, same container, foreground | `26 passed, 2 skipped in 15.48s` | orchestrator re-run |

The ladder is 276 → 46 → 3 failing tests, with the base-line run establishing that the starting 276 were ours. `87 skipped` and `1 xfailed` are constant across sweeps 2 and 3, i.e. nothing was parked to make the number move.

**NOT VERIFIED:** the figure "578 failed / 11624 passed at `8d3576c2`" appears nowhere on disk. It is quoted from memory of an earlier turn, not from an artifact, and should not be cited. The earliest measured point on disk is the sharded sweep above.

### Receipt index

| Artifact | Path | What it proves |
|---|---|---|
| Sharded sweep summary | .thoughtmachine/tmp/n1-sweep-summary.md (workspace root) | 276 ids across 67 files at the first measured point |
| Base-line summary | .thoughtmachine/tmp/n1-sweep-baseline.md (workspace root) | those same 67 files: 0 failures on `dev` `f7e44ceb` |
| Sweep 2 summary | .thoughtmachine/tmp/n1-sweep2-summary.md (workspace root) | 46 failed, 30 files, HEAD `dca4ad12` |
| Sweep 2 full log | .worktrees/entry-policy-n1/.thoughtmachine/tmp/n1-sweep2-full.txt (line 424) | the totals line itself |
| Sweep 3 summary | .thoughtmachine/tmp/n1-sweep3-summary.md (workspace root) | 3 failed, 2 files, HEAD `909a8a87` |
| Sweep 3 full log | .worktrees/entry-policy-n1/.thoughtmachine/tmp/n1-sweep3-full.txt (line 384) | the totals line itself |
| Tracked sweep totals | `docs/receipts/entry-policy-n1-sweeps.md` | the durable copy of the five sweep totals and the FAILED-list md5; the full logs and per-shard summaries stay workspace-local (gitignored) |
| Progress log | `.thoughtmachine/tmp/n1-progress.md` (workspace root, 78 lines) | the per-batch ledger in §4 and the probes below |

Note the split: the summaries are in the workspace root's `tmp`, the full logs are in the worktree's `tmp`, and the worktree's own copy of `n1-progress.md` is a stale 21064-byte version of the 29575-byte root file. Read the root copy.

## 3. Defect board

| # | Defect | Fixed in | Files | Instrument |
|---|---|---|---|---|
| 1 | `session_routes._project_effective` collapsed the stored grant to a flat scalar, re-deriving a decision from it instead of serving the gate's answer | `a6077f87` | 5 | `git log` + `diff --name-only` |
| 2 | host_bash grant path did not go through the single entry-map normalizer (`security_gate.host_bash_grant_enabled`, `tools/host_bash_tool.py`) | `8e8b09d8` | 7 | same |
| 3 | Four scalar readers: `host_port._preflight` dict grant, `git_write_tool` scalar compares and map-wide ask, `check_atomic_operation` via `parse_permission`, and `risk_model` — where `if level is False or level == "banned"` counted an **all-deny entry map as granted** (now `_entry_granted()`) | `ed7451bc` | 9 | diff of `agent/config/risk_model.py` |
| 4 | `ee_solver` missing from the disk fail-closed ceiling sentinel; the +10 git bonus keyed on the flat level (`level in ("write","write_on_feature_branch")`), now `_git_commit_authority()` reading `commit_on_feature_branches`/`commit_all_branches == allow` | `3de36b7b` | 11 | diff of `risk_model.py`; sentinel at `security/security_gate.py:94-105` |
| 5 | Drift default sentinel spelled the entry map incompletely; `worker_thread.GATE_AVAILABLE` was frozen `False` because the circular-import `ImportError` was swallowed | `9f48b382` | 4 | `tools/workspace/worker_thread.py:8064-8092` |
| 6 | No shared spelling for an entry map, and no widening-audit label or ceiling attribution | `a008f9f9` | 5 | new `entry_map_label` at `security/resource_catalog.py:734` |
| 7 | `_session_resource_rows` read the stored grant as a scalar | `19665f1a` | 2 | `git log` |
| 8 | `sandboxed_execution._check_permission` had no entry-map branch; `put_session_permissions` accepted a malformed body instead of 422 | `5f86572f` | 4 | `security/sandboxed_execution.py:170-233` |
| 9 | Two fail-open container gates reached by truthiness: `infra/container_manager.build_image`, `tools/workspace/check_system.py` | `93e6821a` | 3 | `git log` |
| 10 | Four over-refusals: `git_info_tool`, ownership, `knowledge_base`, host_port credential | `dca4ad12` | 5 | `git log` |
| 11 | `ee_solver` grain absent from the two **served** manifests | `2f958497` | 6 | `agent/config/resource_catalog.json`, `agent/config/schema_manifest.json` |
| 12 | Four retired-flat-projection pins in `tests/test_policy_axis_slice2.py` still asserted the flat shape (the `policies` sidecar is now pinned absent) | `41f5848a` | 4 | `git log` |

Test-migration commits, no production code: `df0ed31b` (`tests/test_permission_hierarchy.py` e2e matrix rewritten to N+1, 497+/32−), `b3b64990`, `128600e5`, `21c1a179`, `e7f8a5d0`, `9eb7bb2a`, `3eca42bd`, `2ed88a7a`, `1b49755a`, `200c6c42`, `909a8a87`.

**Two corrections to the plan of record.** (a) The +10 git bonus fix belongs to `3de36b7b`, not `ed7451bc`; (b) `needs_prompt` and `DISPOSITION_ALLOW` are **not** dead — they are still called on the legacy scalar branch at `security/sandboxed_execution.py:243` and `:248`, so that cleanup is not a delete.

### Three probes that decided the shape of the fixes

Recorded in `n1-progress.md` from in-container probes against the worktree, run before each fix:

1. `infra/container_manager.build_image` gated on `if not (dict(getattr(_computed, "effective", None) or {})).get("container")`. An entry map `{"use": "deny"}` is **truthy**, so a denied container grant passed the gate. It is now `evaluate_entry_policy("container", "use", …).allowed is True`, fail-closed on any exception (`93e6821a`); new test `tests/test_build_image_session_grant_gate.py`, 2F → 5P.
2. `tools/workspace/check_system.py`'s `containers` query gated on `if not sp.get("container")` — the same truthiness, so a container-**denied** session enumerated the workspace's containers (the old gate built a `ContainerManager` and returned `status: "ok"`). It now calls `_container_grant_allowed(effective)`; the new test asserts the refusal **and zero manager constructions** (`tests/test_check_system_container_grant_gate.py`, 8 tests; combined with #1, 19 passed).
3. `level_satisfies(grain, required, allowed)` returns `False` for **any** entry map, even `{"read": "allow"}`. That is why `git_info_tool._filesystem_read_allowed` and the `knowledge_base` workspace gate over-refused, and why `check_atomic_operation("git:write", …)` refused containerized git writes — `git` declares `read`, `commit_on_feature_branches`, `commit_all_branches`, `push` and has no `write` entry for a scalar requirement to name. Those four are `dca4ad12`.
4. `_container_policy_denied` returns its fail-closed "capabilities_required" string for **any** non-empty `session_permissions`, because `capabilities` is `None` at every call site; its `cfg.effective.get("container") is False` branch is therefore unreachable. Fail-closed today, latent fail-open only if capabilities are ever threaded through — which is the argument for deleting it (§6.2) rather than wiring it.

## 4. Migration ledger — the 67 files, batch by batch

The 11 test-only commits carry 9 batches, each measured on the file list it names (`n1-progress.md`, 78 lines).

| Batch | Files | Before → after |
|---|---|---|
| #1 | `tests/integration/test_permission_reset_and_ceiling.py` | 5F → 5P |
| #2 | `tests/test_policy_axis_slice2.py` | 4F → 4P, after a ruling: left red first, then rewritten (`41f5848a`) |
| #3 | `tests/integration/test_ui_permission_persistence_flow.py` | 2F → 2P |
| #4 | `tests/test_ci_read_tool.py` | 2F → 2P |
| #5 | `tests/test_container_remove_tool.py` | 2F → 2P |
| #6 | `test_permission_sidecar_clobber_guard`, `test_session_permissions_restart_fix`, `test_session_switch_preserves_grants` | 6F → 6P (2 each) |
| #7 | `test_visual_grain_closure`, `test_backend_truth_vault_ownership`, `test_cap_funnel`, `test_worker_agent_transplant`, `test_container_record_drift_display_truth` | 7F → 7P; combined `7 failed, 55 passed` → `62 passed in 7.36s` |
| #8 | `test_container_restart_tool`, `test_git_push_verb`, `test_level_rank_completeness`, `test_mcp_identity_wiring`, `test_permission_disk_staleness`, `test_permission_refresh_ws_clobber_guard` | 6F → 6P; combined `6 failed, 64 passed, 2 skipped` → `70 passed, 2 skipped in 8.72s` |
| #9 | `test_resolve_container_config_fail_closed`, `test_session_config`, `test_vault_read_failure_warning` (plus 2 manifest-parity files left red) | 3F → 3P; combined `5 failed, 47 passed` → `2 failed, 50 passed`, the two residuals being the `ee_solver` manifest gap |
| manifest close | `test_resource_catalog_endpoint`, `test_workspace_resource_catalog`, `security/test_git_execution_mode_field`, `test_resource_catalog_single_store` | pins widened to 12 names (`2f958497`); 19-file set `1 failed, 181 passed`, then a 49-file catalog sweep `2 failed, 2316 passed` |
| tail | `test_worker_disk_mode_inheritance` (now 9P), `test_workspace_import_references` (8P), `test_workspace_info` (3P), `test_two_axis_policy_deny_wire` (22P) | 1F → 1P each |

Two things the ledger shows that a sweep total cannot. First, the two residual reds after the manifest fix were **re-run on a copy with `ee_solver` stripped out** to establish they were independent of that change (they were) before being migrated at the tail. Second, `tests/test_tm_witness.py` and `tests/test_server_import_no_signal_hijack.py` were each declared out of scope on measured evidence **before** sweep 3 saw them again (§5).

Every row is a shape migration, not a loosening: the batch notes record the same assertions re-spelled (e.g. `eff["filesystem"] == "banned"` → `{"read": "deny", "write": "deny"}`, `["container:true"]` → `["container:use"]`), with no skip, xfail or deleted assertion, and `git status` showing only the named test files modified per batch.

## 5. The three failures that remain

Sweep 3 ends with 3 failures in 2 files, both **absent from the sweep-2 failure set** and therefore untriaged:

| Test id | File | Isolated |
|---|---|---|
| `test_server_import_does_not_hijack_signal_handlers` | `tests/test_server_import_no_signal_hijack.py` | passes |
| `test_cli_import_does_not_hijack_signal_handlers` | `tests/test_server_import_no_signal_hijack.py` | passes |
| `test_forwarded_sighup_is_unhandled_signal` | `tests/test_tm_witness.py` | passes |

Both files pass when run alone in the same container against the same tree (`26 passed, 2 skipped`), so this is order- or pollution-dependent, not a deterministic break: something earlier in the full run leaves a signal handler installed. Neither file is touched by this branch (`git log` diff-stat over the branch lists neither), which makes a pre-existing ordering hazard likely — **not proven**.

Two earlier observations agree. Batch #6 saw `tests/test_server_import_no_signal_hijack.py` give `6 failed, 2 passed` in a 4-file baseline while its two sweep ids passed in isolation and in the combined 4-file run, and left the file untouched as order-dependent. Batch #9 saw `tests/test_tm_witness.py` green in its 6-file baseline and green in isolation (`24 passed, 2 skipped in 14.55s`), and left it untouched for the same reason. Both decisions were reasonable on the evidence available; both are now open again, and the `ee_solver` manifest change (`2f958497`) landed after those diffs, which is the one thing that changed between sweep 2 and sweep 3.

**BASE SWEEP RECEIPT (answers, and replaces, the NOT VERIFIED line that stood here):** a full single-invocation sweep on a DETACHED worktree at the base commit `f7e44ceb`, same command as sweep 3 (`PYTHONPATH=$PWD python3 -m pytest tests -q -p no:warnings --tb=no -rf`, same persistent container `n1-sweep3`):

| Run | HEAD | Instrument | Result |
|---|---|---|---|
| **BASE sweep** | **`f7e44ceb`** (`dev`; detached worktree `.worktrees/base-f7e44ceb`, no source file edited) | same command as sweep 3, launched 16:02:14 UTC, finished ~16:14 UTC | **3 failed** / 12380 passed / 87 skipped / 1 xfailed / 17 subtests passed in 762.11 s |
| Sweep 3 (this branch) | `909a8a87` | same command | **3 failed** / 13126 passed / 87 skipped / 1 xfailed / 17 subtests passed in 719.80 s |

The two `-rf` FAILED lists are **byte-identical** (both md5 `0499459113a567cf41b0a79f4b842299`; `diff` of the two lists is empty) — the same **3 ids on the same 2 files**. **All three failures therefore reproduce on the BASE commit: this is a pre-existing full-sweep ordering hazard, NOT introduced by this branch.** The +746 passed is the tests this branch adds. Receipt: .thoughtmachine/tmp/n1-base-sweep-summary.md; full log .worktrees/base-f7e44ceb/.thoughtmachine/tmp/base-sweep-full.txt.

**Addendum 2026-12-21 (base receipt):** the receipt above closes the "**not proven**" caveat two paragraphs up: the pre-existing reading is now measured, not inferred. The report's pin is unchanged — every claim about the branch is still pinned to `feat/entry-policy-n1` = `909a8a87`; the base sweep is a separate measurement on base `dev` = `f7e44ceb`, not a re-pin.

## 6. What is still legacy on this branch

1. **Frontend (S7) not migrated.** `web_ui/frontend/src/components/SessionResourceList.jsx` still reads `row.session_level`, `row.session_policy` and `row.effective_level` and still branches on the `'banned'` token (lines 14–27, 54–82). The backend now serves an entry map, so this panel is reading a shape that no longer exists for any row whose grant was stored in the new form. It is the single largest known hole.
2. **Dead-but-present code (N+1b).** `infra/resource_container_manager.py:1274` (instance) and `:1941` (module-level) both define `_container_policy_denied`; a search over `infra/`, 235 non-test files and 775 test files finds **no caller for either**, and the probe in §3 section 4 explains why nobody noticed: at every call site it would have returned the same fail-closed string regardless of the grant. The N+1b names also still sit in `security/permission_axis.py` (import at `:77`, `PROMPT_LEVEL = "ask"` at `:110`, `lowest_non_banned_tier` at `:312`). Two of the N+1b helpers are live on the legacy scalar branch (§3), so this is a per-symbol cleanup, not a module delete.
3. **Cosmetic legacy readers** — warning logs in `container_manager`, message text in `visual_tool`, display helpers in `check_system`, the `effective_level` display in `session_routes`, UI labels in `config_manager`/`server`, and the `container:write` atomic spelling in `server.py`. **NOT VERIFIED** line-by-line this session; carried from the plan of record.
4. **The vault resources.json (S4) and S5** are untouched. **NOT VERIFIED** beyond being absent from every commit on the branch.

## 7. Asks of the engineer

1. Push `feat/entry-policy-n1` (`909a8a87`) and open the PR against `dev`; no body has been written yet.
2. Decide the two §5 signal failures before merge: either they are a pre-existing ordering hazard (then run the same full sweep on `f7e44ceb` to say so with a receipt) or they are ours (then they are the only real red left). **Update 2026-12-21 (base receipt): the receipt is now in — the same 3 ids fail on `f7e44ceb` under the same full sweep (§5), so the merge gate is satisfied on this point and the ask reduces to an engineer-side acknowledgement that these 3 reds are pre-existing.**
3. S7 — the frontend panel. Until it lands the UI is reporting a shape the backend stopped serving.
4. Confirm the N+1b cleanup scope as per-symbol, given the two live call sites above.
5. The KB branch `chore/kb-night-shift-friction-2026-12-20` is `cc6459f5bbb18555faf9a1ced23c5284473a458a` (`git_read rev_parse`); it is not part of this branch and nothing in this report depends on merging it.

## 8. Method rules that paid off

1. **Baseline the same file list, not the same suite.** Running the 67 failing files on `dev` turned "276 failures" into "276 regressions" in one move; without it the next hour would have been spent classifying 276 rows by hand.
2. **A full sweep is only a measurement if the tree is pinned.** Sweep 2 (`dca4ad12`) and sweep 3 (`909a8a87`) name different HEADs, so the 46 → 3 delta is the work between them, not two readings of one tree. Sweep 3 records `git status` clean at launch.
3. **Re-run the failures alone before believing them.** Two of the three remaining reds are green in isolation; without that step, three green files would have been "fixed" by guesswork.
4. **A commit can be found by its diff, not its message.** `3de36b7b` says "gate sentinel + risk model"; the +10 bonus change is only visible in the `risk_model.py` hunk. Reading one file's diff caught a misattribution in the plan of record.
5. **"Dead" is a search result, not an intuition.** `needs_prompt` looked dead until the legacy scalar branch was read; the two `_container_policy_denied` definitions genuinely have no callers across 1010 files.
6. **"Left untouched" needs a re-run in the harness that will fail.** Both §5 files were ruled out of scope on evidence from a 4- and a 6-file run; sweep 3, a 13 000-test run, still shows them red. A leave-it ruling should be re-tested at the size of the run that will judge it.
7. **A served manifest is code.** `2f958497` touched two JSON manifests and was the only fix that could not be made from a test; two tests (`test_r13_step6_vocabulary_closure`, `test_schema_manifest_parity`) sat red until it landed, because they read the shipped file, not a fixture.

## 9. Tooling friction found this session

1. A full `pytest tests` run takes ~720 s and the worker turn cap is 600 s. The working shape is a detached launch inside the persistent container plus polling; a foreground run dies mid-suite and leaves no totals.
2. Two worker runtime failures: one returned a stale payload from the previous turn, one reported "Unknown error" **after** its edits had already landed. Both had to be reconciled against `git status` before continuing — a failed response is not evidence that nothing was written.
3. `git_read rev_parse` on a branch that was never pushed fails with git's own "unknown revision" text; that is the only reliable way to check "is this pushed" without a remote query.
4. `GlobTool` silently returns zero results rather than an error, which reads exactly like "no such files": a brace pattern, `*engineer-report*`, and plain `*.md` in `docs/` all reported 0 matches for files `DirectoryTreeTool` listed in the same directory. Everything file-existence related in this report was therefore settled with `DirectoryTreeTool`, not `GlobTool`.
5. The root `.thoughtmachine/tmp/n1-progress.md` and the worktree copy diverged (29575 vs 21064 bytes); the root copy was newer. Two locations for one log is a trap.
6. The sandbox image has no `git` (`/bin/sh: git: not found`) and `host_bash` is denied by this session's grant, so there is no single `git log --numstat` view: per-commit attribution has to be assembled from one `git_read diff` call per commit.
7. `DirectoryCreator`/`FileEditor` write into the worktree path, not the workspace root; the worktree's own `.thoughtmachine/tmp` is a second, silently older copy of anything kept there.

## 10. The 24 commits, oldest first

| # | Commit | Kind | What it is |
|---|---|---|---|
| 1 | `df0ed31b` | tests | `tests/test_permission_hierarchy.py` e2e matrix rewritten to N+1 (+497/−32) |
| 2 | `a6077f87` | code | bug 1 — retire the flat projection |
| 3 | `8e8b09d8` | code | bug 2 — host_bash through the one normalizer |
| 4 | `ed7451bc` | code | bug 3 — the four scalar readers + risk-model all-deny grant |
| 5 | `3de36b7b` | code | bug 4 — `ee_solver` in the disk sentinel + the +10 git bonus |
| 6 | `9eb7bb2a` | tests | literal migration |
| 7 | `9f48b382` | code | bug 5 — drift sentinel + `GATE_AVAILABLE` no longer frozen `False` |
| 8 | `e7f8a5d0` | tests | literal migration |
| 9 | `21c1a179` | tests | literal migration |
| 10 | `a008f9f9` | code | bug 6 — `entry_map_label`, widening-audit label, ceiling attribution |
| 11 | `128600e5` | tests | literal migration |
| 12 | `19665f1a` | code | bug 7 — `_session_resource_rows` reads the entry map |
| 13 | `5f86572f` | code | bug 8 — sandboxed-execution entry-map branch + 422 on a malformed PUT |
| 14 | `3eca42bd` | tests | literal migration |
| 15 | `93e6821a` | code | bug 9 — the two fail-open container gates |
| 16 | `dca4ad12` | code | bug 10 — the four over-refusals (this is sweep 2's HEAD) |
| 17 | `b3b64990` | tests | literal migration |
| 18 | `41f5848a` | code | bug 12 — the four retired flats-projection pins rewritten as entry-map pins |
| 19 | `2ed88a7a` | tests | literal migration |
| 20 | `1b49755a` | tests | literal migration |
| 21 | `200c6c42` | tests | literal migration |
| 22 | `2f958497` | code | bug 11 — `ee_solver` into both served manifests |
| 23 | `909a8a87` | tests | last migration; this is sweep 3's HEAD |
| — | `8d3576c2` | base | the commit this branch starts from, below the 23 above |

12 code commits, 11 test-migration commits, oldest first as `git log` returned them. `41f5848a` carries the `tests/test_policy_axis_slice2.py` rewrite and is counted as code because it is a source-adjacent contract change (the `policies` sidecar is now pinned **absent**), not a literal swap.

## 11. Nothing in this report is a substitute for these measurements

**NOT VERIFIED:** any browser click-through of the session-resource panel after the shape change; the line numbers of the cosmetic legacy readers in §6.3; and the 276 / 46 / 3 sweep totals are transcribed from the summary files, not re-run in this turn. Everything in §2 and §3 was re-read from disk (summary files, full logs, `git log`, `git_read diff`), not recalled.
