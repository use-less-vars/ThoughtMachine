# PR / branch ownership ledger

Measured 2026-12-06 on `docs/gen79-handoff` with `git_read` only. Every sha below is
the full 40-character object id, read from a ref, not copied from a conversation.

**Shas are pins, not descriptions. If the sha disagrees with the row, the row is
stale and must be re-measured before anything is merged, rebased or killed.**

Re-measure one row with:

```
git_read rev_parse refs/heads/<branch>
git_read rev_parse refs/remotes/origin/<branch>    # same sha = pushed
```

Scope of what git can prove: a sha, whether a branch exists on `origin`, and whether
a branch is an ancestor of `dev` (i.e. merged). PR numbers, CI conclusions and local
test runs are operator/UI facts and are marked as such below where they appear.

## Right now

| PR | branch | owner | head sha | state | gate / next action |
|---|---|---|---|---|---|
| #580 | chore/repo-hygiene-guard | Agent 1 | 11b2cbd65579a24b70227a3a0e7f6a5aef5f3bff | pushed — local and `origin` refs identical; not an ancestor of `origin/dev`; CI re-running | merge only when the macOS Platform Matrix check is green. Local run by the main agent on this sha: `tests/test_repo_hygiene_allowlist.py` 27 passed, `tests/test_api_key_hygiene.py` 40 passed, and the negative control bites |
| #584 | fix/query-draft-survives-remount | Agent 1 | 6bfa284c2d9fc4caaf03dc313807c087eb928c27 | pushed — local and `origin` refs identical; not an ancestor of `origin/dev`; 14/14 checks green when last seen | merge |
| no PR yet | fix/pause-killswitch | Main agent | 998cab5f608eb008a3adb70e5cd85143792877af | 4 commits, unpushed — no `origin` ref exists | gates: (a) full non-docker sweep on exactly 998cab5f608eb008a3adb70e5cd85143792877af — RAN, RED: `/tmp/sweep3.exit` says `EXIT=1`; summary verbatim `3 failed, 9276 passed, 78 skipped, 2 deselected, 1 xfailed, 40 warnings, 14 subtests passed in 632.38s (0:10:32)`; FAILED `tests/test_server_import_no_signal_hijack.py::test_server_import_does_not_hijack_signal_handlers`, `tests/test_server_import_no_signal_hijack.py::test_cli_import_does_not_hijack_signal_handlers`, `tests/test_tm_witness.py::test_forwarded_sighup_is_unhandled_signal` — qualifier: the same three tests PASSED in a previous full sweep on 1e6fe937 and FAILED on base b434e0913f00add18a06724dfeff346565a3cf4a in a 6-file batch, so they are order- or environment-dependent, CONFIRMED: the base full sweep at b434e0913f00add18a06724dfeff346565a3cf4a reproduced all three (`/tmp/base_sweep.exit` = `EXIT=1`; `3 failed, 9235 passed, 78 skipped, 2 deselected, 1 xfailed, 40 warnings, 14 subtests passed in 635.81s (0:10:35)`), so no red is branch-attributable — this branch adds none; (b) manual protocol on dev 3ea26bfd57146d98d924ba61c2e874bf5f46bfd0 beforehand, then step 4b after this branch merges — the kill switch has to prove a process died, not merely that the wait stopped being watched. MUST NOT be rebased — merge it. Measured 2026-12-06: `origin/dev` has advanced to 3ea26bfd57146d98d924ba61c2e874bf5f46bfd0 while this branch sits on b434e0913f00add18a06724dfeff346565a3cf4a. A rebase is not required: this repo merges with merge commits (`Merge pull request #NNN` appears throughout the history), so a branch with a behind base merges cleanly provided no files overlap. Measured with `git_read diff --name_only`, and dev's 18 changed files since b434e0913f00add18a06724dfeff346565a3cf4a (`changed_paths: 18`, `complete: true`) are: .gitignore, .thoughtmachine/knowledge/personal/lessons_learned.md, .thoughtmachine/knowledge/project/PRIORITIES.md, .thoughtmachine/knowledge/project/lessons_learned.md, scripts/check_repo_hygiene.py, scripts/gen_handoff.py, scripts/git_read.py, scripts/kb_audit.py, scripts/verify_fix.py, tests/test_host_port_kill_switch.py, tests/test_repo_hygiene_allowlist.py, tests/test_scripts_git_read.py, tests/test_tool_import_declaration_match.py, web_ui/frontend/src/components/QueryBar.jsx, web_ui/frontend/src/components/__tests__/QueryBar.images.test.jsx, web_ui/frontend/src/components/__tests__/QueryBarDraftSurvivesRemount.test.jsx, web_ui/frontend/src/components/__tests__/SessionTabKeepMounted.test.jsx, web_ui/frontend/src/store/useStore.js; this branch's 13 (`changed_paths: 13`, `complete: true`) are: infra/container_exec_kill.py, infra/container_manager.py, tests/manual_protocol_pause_stop.md, tests/test_container_exec_drift.py, tests/test_container_exec_interrupt.py, tests/test_container_exec_kill.py, tests/test_container_interface_contract.py, tests/test_container_status_shallow.py, tests/test_paused_envelope_evidence.py, tests/test_worker_thread_turn_cancel_binding.py, tests/tools/test_container_control.py, tools/cancellation.py, tools/workspace/worker_thread.py. The intersection is EMPTY, so dev's advance conflicts with nothing in this branch. This branch and `fix/container-refusal-names-holders` both edit `infra/container_manager.py`, but in different regions: this branch's hunks land at new-side lines 120-148, 2667-2690, 2714-2726, 2747-2854, 2861-2900 and 2903-2926, the refusal branch's at 2055-2075 and 6079-6125. Measured against b434e0913f00add18a06724dfeff346565a3cf4a, the two ranges are disjoint (nearest edges 592 lines apart, far outside any diff context), so git merges them in EITHER order; a conflict would need a later change to move the other's context. |
| no PR yet | fix/container-refusal-names-holders | Main agent | d5264db345b2d85f76eed9fe3d4c425520c8e003 | 1 commit, unpushed — no `origin` ref exists | gate CLOSED — `tests/docker/test_container_lifecycle.py` is run and green: OPERATOR-HOST measurement, 2026-12-06, against d5264db345b2d85f76eed9fe3d4c425520c8e003 on the worktree `.tmp-wt-refusal`, `python -m pytest tests/docker/test_container_lifecycle.py -q` returned `20 passed, 25 warnings in 33.11s` (attributed to the operator's host run: the docker-marked tests cannot run inside a container here, so no agent measured this). Next: push, merge — the docker-marked file is now run and green, and the branch's other tests were already 38 + 49 passed. No rebase needed before merge: `origin/dev` has advanced to 3ea26bfd57146d98d924ba61c2e874bf5f46bfd0 while this branch sits on b434e0913f00add18a06724dfeff346565a3cf4a, and merge commits are this repo's convention (`Merge pull request #NNN` in the history), so a behind base merges cleanly provided no files overlap. Measured with `git_read diff --name_only`, and dev's 18 changed files since b434e0913f00add18a06724dfeff346565a3cf4a (`changed_paths: 18`, `complete: true`) are: .gitignore, .thoughtmachine/knowledge/personal/lessons_learned.md, .thoughtmachine/knowledge/project/PRIORITIES.md, .thoughtmachine/knowledge/project/lessons_learned.md, scripts/check_repo_hygiene.py, scripts/gen_handoff.py, scripts/git_read.py, scripts/kb_audit.py, scripts/verify_fix.py, tests/test_host_port_kill_switch.py, tests/test_repo_hygiene_allowlist.py, tests/test_scripts_git_read.py, tests/test_tool_import_declaration_match.py, web_ui/frontend/src/components/QueryBar.jsx, web_ui/frontend/src/components/__tests__/QueryBar.images.test.jsx, web_ui/frontend/src/components/__tests__/QueryBarDraftSurvivesRemount.test.jsx, web_ui/frontend/src/components/__tests__/SessionTabKeepMounted.test.jsx, web_ui/frontend/src/store/useStore.js; this branch's 4 (`changed_paths: 4`, `complete: true`) are: infra/container_manager.py, tests/docker/test_container_lifecycle.py, tests/test_registry_wiring.py, tests/test_worker_stale_container_cleanup.py. The intersection is EMPTY. This branch and `fix/pause-killswitch` both edit `infra/container_manager.py`, but in different regions: this branch's hunks land at new-side lines 2055-2075 and 6079-6125, the kill branch's at 120-148, 2667-2690, 2714-2726, 2747-2854, 2861-2900 and 2903-2926. Measured against b434e0913f00add18a06724dfeff346565a3cf4a, the two ranges are disjoint (nearest edges 592 lines apart, far outside any diff context), so git merges them in EITHER order; a conflict would need a later change to move the other's context. |
| #585 | docs/gen79-handoff | Main agent | 168c34f5468df60bd31189d44d0af49955e52219 | pushed — local and `origin` refs identical; PR #585 open; the branch tip contains the two docs and this ledger itself, so the row can never pin the commit that adds it — read `git_read rev_parse refs/heads/docs/gen79-handoff` when the pin matters. | review, merge |
| #582 | docs/gen76-kb-corrected | Agent 1 | 3b591bb9bc2e5d2da94997c2676ad144dfbfc71f | MERGED — ancestor of `origin/dev`, merged as a947ba841760f6b2f3da2643eee1a04f33b45454 ("Merge pull request #582 from use-less-vars/docs/gen76-kb-corrected") | nothing |
| no PR yet | KB split: `machinery_facts` / `session_log` / `problems_for_engineers`, plus a hard size cap in `scripts/kb_audit.py` | Agent 1 | none | ruled design-first | do NOT execute the file moves until the pause/stop protocol is verified; design doc and the size check only |
| UNKNOWN | fix/pause-control-plane | UNATTRIBUTED — do not guess | 36b8b826db42f6877d7f586305e76020f00e49ff | branch exists and is pushed — local and `origin` refs identical; not an ancestor of `dev` | the operator confirms the owner before anyone touches it. An unfalsifiable owner is worse than a blank |

## Re-measured after #585 merged (the rows named here are stale; the table above is not edited)

| what | sha | read from |
|---|---|---|
| `origin/dev` | 2e7549b24a16f511e028efc93f46f68a814871eb | `refs/remotes/origin/dev` — `Merge pull request #585 from use-less-vars/docs/gen79-handoff`, 2026-12-06 23:11:35 +0100; this is `dev`'s real tip |
| `dev` locally | 3ea26bfd57146d98d924ba61c2e874bf5f46bfd0 | `refs/heads/dev` — `Merge pull request #580 from use-less-vars/chore/repo-hygiene-guard`; ONE commit behind `origin/dev` |
| #580 `chore/repo-hygiene-guard` | 11b2cbd65579a24b70227a3a0e7f6a5aef5f3bff merged as 3ea26bfd57146d98d924ba61c2e874bf5f46bfd0 | `refs/remotes/origin/dev` — MERGED, and the merge commit IS the sha the row above still prints as the local `dev` tip, so that row's claim of "not an ancestor of `origin/dev`" is stale |
| #584 `fix/query-draft-survives-remount` | 6bfa284c2d9fc4caaf03dc313807c087eb928c27 merged as 26d94bad1a310d327fac55168030d7ef3559bd2f | `refs/remotes/origin/dev` — MERGED as this merge commit |
| #585 `docs/gen79-handoff` | 168c34f5468df60bd31189d44d0af49955e52219 merged as 2e7549b24a16f511e028efc93f46f68a814871eb | `refs/remotes/origin/dev` — MERGED only up to 168c34f5468df60bd31189d44d0af49955e52219, the branch tip as pushed when it merged |
| `docs/gen79-handoff` ledger commits after that | 5013f928f126f09cf716167d94330e07fd8691e9, 435d42a2b66709a2603deef130266c1bd7c40c2c and dd917e16564456a7a755936274983ee0c214e6ef measured NOT ancestors of `2e7549b24a16f511e028efc93f46f68a814871eb` | `merge_base --is_ancestor` against `refs/remotes/origin/dev`. Do not enumerate this list by hand: every ledger commit on this branch that postdates 168c34f5468df60bd31189d44d0af49955e52219 is outside dev until someone re-runs that check |
| #589 (follow-up carrying those commits) | branch `docs/gen79-handoff` pushed at dd917e16564456a7a755936274983ee0c214e6ef (`refs/remotes/origin/docs/gen79-handoff`) | PR #589 open is OPERATOR-REPORTED. Note the consequence: pushing another commit onto this branch moves the open PR's head, so a ledger edit made while the PR is under review re-triggers review |
| #586 `chore/kb-size-ratchet` (Agent 1) | 801596bfa5323e4b50dc587fae88179ffe3f9b76 | `refs/remotes/origin/chore/kb-size-ratchet` — the branch exists on `origin`, measured. That it is the branch behind PR #586 is OPERATOR-REPORTED, not a git fact |
| `fix/pause-killswitch` | 998cab5f608eb008a3adb70e5cd85143792877af | `refs/heads/fix/pause-killswitch` = `refs/remotes/origin/fix/pause-killswitch` — PUSHED, and it is **PR #587**. The git half is measured; the PR number is OPERATOR-REPORTED from the GitHub UI, because this seat has no `gh` and no egress |
| `fix/container-refusal-names-holders` | d5264db345b2d85f76eed9fe3d4c425520c8e003 | `refs/heads/fix/container-refusal-names-holders` = `refs/remotes/origin/fix/container-refusal-names-holders` — PUSHED, and it is **PR #588**. PR number OPERATOR-REPORTED, same caveat |
| gate (b) baseline for the pause/stop protocol | 2e7549b24a16f511e028efc93f46f68a814871eb | `refs/remotes/origin/dev` — gate (b) above says "on dev 3ea26bfd…"; run it on THIS sha instead, because 3ea26bfd57146d98d924ba61c2e874bf5f46bfd0 is no longer `dev` |
| state of the four open PRs as of the operator's screenshot | #586 18/22 checks, #587 16/22, #588 16/22, #589 1/22 | OPERATOR-REPORTED and transient. A check count is not a conclusion: nobody has reported a completed run, so no row here claims a green |

#586 is consistent with this ledger's own ruling rather than a breach of it: the size ratchet is the
size check that ruling allowed, while the KB file moves stay blocked until the pause/stop protocol is
verified.

Two facts this table records rather than hides:

- `dev` locally is 3ea26bfd57146d98d924ba61c2e874bf5f46bfd0; `origin/dev` is
  2e7549b24a16f511e028efc93f46f68a814871eb (`Merge pull request #585`, measured 2026-12-06
  with `git_read rev_parse refs/heads/dev` and `git_read rev_parse refs/remotes/origin/dev`),
  so the local branch is ONE commit behind: 3ea26bfd57146d98d924ba61c2e874bf5f46bfd0 is the
  `Merge pull request #580` commit, not `dev`'s tip. Nothing here is ahead of `origin`, but
  anything cut from local `dev` today is missing everything #585 merged, 168c34f5468df60bd31189d44d0af49955e52219
  and the ledger commits on top of it. The earlier reading in this bullet's place — local
  `dev` level with `origin` at 3ea26bfd57146d98d924ba61c2e874bf5f46bfd0, and before that the
  b434e0913f00add18a06724dfeff346565a3cf4a / a947ba841760f6b2f3da2643eee1a04f33b45454 pair — is now stale.
- A worktree branch named `wt/03ee2b77-a7f4-439e-a611-5e18190e61ec` also exists, at
  c8b2f618c123ddc3dbe2561039bdf892e7381ad3 (2026-11-24, pasted-image retention). It is
  not `fix/pause-control-plane` and carries no ownership claim here.

## Known suite-level reds (not owned by any branch)

Three tests fail at full-suite scale on **both** the base commit and a feature branch, and pass in
isolation on both. Measured 2026-12-06 in the same container with the same invocation
(`python -m pytest tests -q -m "not docker" -p no:randomly -p no:cacheprovider`):

- base `b434e0913f00add18a06724dfeff346565a3cf4a`: `3 failed, 9235 passed, 78 skipped, 2 deselected, 1 xfailed, 40 warnings, 14 subtests passed in 635.81s` (`/tmp/base_sweep.log`, `EXIT=1`)
- branch `fix/pause-killswitch` `998cab5f608eb008a3adb70e5cd85143792877af`: `3 failed, 9276 passed, 78 skipped, 2 deselected, 1 xfailed, 40 warnings, 14 subtests passed in 632.38s` (`/tmp/sweep3.log`, `EXIT=1`)
- the same two files in isolation on both trees: 26 passed, 2 skipped in ~15 s

The three, identical on both sides: `tests/test_server_import_no_signal_hijack.py::test_server_import_does_not_hijack_signal_handlers`, `tests/test_server_import_no_signal_hijack.py::test_cli_import_does_not_hijack_signal_handlers`, and `tests/test_tm_witness.py::test_forwarded_sighup_is_unhandled_signal`.

Consequence for reading any sweep: a full-suite run reports `3 failed` on a clean tree. A branch does
not own those three, and a green sweep claim that omits them is false. The mechanism is order-dependent,
not established: `tests/test_tm_witness.py:604` forks inside a multi-threaded pytest process (the suite
itself warns about it), and the two hijack probes see a SIGINT handler already installed at import time.
Fixing them is separate work and belongs to nobody in this ledger until someone takes it.

## Lanes

- Agent 1 owns frontend/UI, CI and macOS failures, and KB structure.
- Main agent owns backend transactions, container exec/kill mechanics, protocol instrumentation, and sha-pinned ledgers.
- The operator owns everything an agent cannot do: pushes (agents have no credentials or egress), merges, removing `resource` containers (an agent session may remove its own `ephemeral`/`persistent` ones), and the UI presses for protocol steps 1, 2, 6 and 7.

## Triage

Has a PR number and touches frontend, CI or docs → Agent 1; touches exec, pause, containers or the protocol → main agent; needs a human hand on the machine → operator.
