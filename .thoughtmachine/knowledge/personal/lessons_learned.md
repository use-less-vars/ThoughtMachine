---
tier: 0
title: Lessons learned - the rule each past mistake bought
owner: housekeeping
last_verified: 2026-12-05
verified_against: []
expires_when: never
---

# Lessons Learned — index (2026-10-29)

Hot file. The full lesson log (2025-04-11 to 2026-10-29) was archived on
2026-10-29 to `personal/lessons_learned_archive_2026-10-29.md` (569,256 B,
2,671 lines, 393 `## ` headings). This file is the index and the live append
area; the archive is the source of truth. Do NOT rename or move either file:
`tools/knowledge_base.py` hard-codes `personal/lessons_learned.md`, and
`_mode_status` reads the first Current Status section from
`personal/task_tracker.md`.

**Pointer format.** `archive:LNNNN` = line NNNN of the lessons archive **as it
exists today**. A 4-line header was prepended during the restructure, so
**archive line = original line + 4**; every number below is already post-shift.
Re-check any pointer with `sed -n "NNNN,NNNN+6p"`.

> Older entries (63 of 120) archived verbatim to personal/lessons_learned_archive_2026-11-05.md. Do not rewrite those entries here.

## 2026-12-01 - Gen 72 (cont.) - four frictions that cost the operator time

**1. `lsof -ti:PORT` is not a listener query, and I killed his browser with it.** Given
`lsof -ti:8000 | xargs -r kill` to clear a stuck port, the output of
`lsof -ti:8000 | xargs -r ps -o pid,etime,cmd -p` showed TWO pids: the backend
(`python -m web_ui.backend.server --serve-frontend`) and `/snap/firefox/.../firefox`.
`lsof -ti:PORT` lists every process holding that port, listener AND client. Use
`lsof -ti:PORT -sTCP:LISTEN` or `ss -ltnp 'sport = :PORT'`, which name the listener and
its command line. A restart instruction that cannot distinguish a leaked listener from
the instance the operator is using is a footgun, not a convenience.

**2. The KB file is a merge hazard, and it cost three separate frictions in one session.**
`.thoughtmachine/knowledge/personal/lessons_learned.md` is append-heavy and written by
multiple sessions on multiple branches, so: (a) it blocked `git checkout dev` with
"local changes would be overwritten"; (b) it blocked a rebase on the first of three
commits; (c) two of those three kb commits turned out to be duplicates of content already
upstream (git said "patch contents already upstream" in its own words). Every branch
appends at the same tail, so conflicts are structural, not bad luck. Rule: never let a
routine KB write ride in a feature PR; when rebasing over it, expect the tail conflict
and check whether the incoming patch is a duplicate BEFORE resolving. Structural fix:
dated per-session files under a directory, so no two sessions ever write the same file.

**3. A linked worktree makes `.git/<state>` look like a missing directory.** In
`~/PycharmProjects/ThoughtMachine-dev`, `.git` is an 84-byte gitfile, so
`ls .git/CHERRY_PICK_HEAD` answers "Not a directory" - which reads like a path problem
and not like "no cherry-pick in progress". Use `git rev-parse --git-dir` before probing
state files, or `git status` (it prints the in-progress banner itself).

**4. The merge gate's named bypass has now produced a receipt: a force-push deleted
history.** In one minute, `dev` accepted a direct push bypassing "13 of 13 required
status checks are expected" and "Changes must be made through a pull request", then a
force-push bypassing "Cannot force-push to this branch" - and that force-push removed a
pushed commit (`81bb6706`) from `origin/dev`. The ruleset's `bypass_actors` with
`current_user_can_bypass: always` is not a theoretical footnote; the cost was 50 lines of
history that survived only on a safety branch and in the reflog. Do not run
`git gc --prune=now` while orphaned commits hold unrecovered content.

## Gen 72 machinery, second batch (worker runtime, gh transport, delivery)

**M1. `gh pr edit` is unusable on gh 2.45.0.** It is GraphQL-only and its query selects `repository.pullRequest.projectCards`; GitHub retired Projects (classic), so the call exits 1 with a deprecation error *before any mutation*. This affects EVERY PR, not one. Use REST: `gh api -X PATCH repos/OWNER/REPO/pulls/N -F body=@<file>` (uppercase `-F` is the flag that reads an `@file` value from disk; lowercase `-f` would send the literal string `@<file>`). Matches the rule in `working_agreements.md:611`. Probe `gh pr edit` before putting it in a handoff — same class of error as `gh pr update-branch` not existing.

**M2. A worker instance accumulates token_usage ACROSS spawns in a session, and at the cap the guard strips every tool.** Symptom: `Tool 'DockerCodeRunner' not allowed. Reason: token. Allowed: Respond, SummarizeTool, WorkingDocument.` — the worker can only write prose, and it will (correctly) report that it did nothing rather than fake edits. Detect via `restriction_reason: "token"` or `cut_by: "agent_turn_restriction"` in telemetry. Remedy: `Worker(action="spawn", force=True)`, which parks this session's instance and starts a clean one; the vault's other sessions are untouched.

**M3. `WorkerQueryTimeout` with `spawned: true` and NO reply does not mean no work.** A 541s process-mode timeout produced zero response text, yet the worker had completed every edit in its brief. NO REPLY IS NOT NO WORK — measure the tree (`git status`, `git diff --stat`) before re-dispatching, or you will dispatch the same edits twice. The timeout note even says it: "It is registered and can be retried via action='query'."

**M4. host_bash has a ~120s foreground cap and runs /bin/sh (dash).** `PIPESTATUS` fails with "Bad substitution"; process substitution in `<( )` is a syntax error. Long test runs must detach and be polled, or be split. A `pytest -k` selection that takes >120s can never produce a summary line in one call — plan receipts around that instead of discovering it.

**M5. A worker that refuses to improvise around a broken mandated command is doing its job.** When `gh pr edit` failed, the worker wrote the corrected artifact to disk, named the failing layer, printed the exact REST alternative, and did NOT run it. The orchestrator then authorized the transport explicitly. Do not reward improvisation; do authorize the alternate transport in writing so the next step is instruction, not invention.

**M6. Delivery shape: the PR body is an artifact that can drift from the diff.** A body authored before a fifth file was added said "Three files" while listing four and shipping five. In a PR whose subject is counts that lie, that is not a cosmetic defect. Re-derive the counts in the body from `changedFiles`/`commits` at publish time.

**M7. `--delete-branch` and branch deletion when worktrees own the names**: merge succeeds, deletion fails, and the error reads like a merge failure. Omit it.

**M8. Squash merges mean `git branch -d` will refuse** (the branch commits are not ancestors of dev). Removing the worktree is the cleanup: `git worktree remove .worktrees/<name>`.

## Gen 72 — machinery batch 3 (delivery path, invisible docs, measurement traps)

**M1. Two working docs were invisible to git and nobody noticed for a session.**
`.gitignore:143` is `docs/*` with ~25 selective `!` negations. New docs
(`SECURITY_BOUNDARY.md`, `GUARANTEES.md`, `DESIGN_AUTHORITY_RECONCILER.md`) were
committed to disk and never reached git, because a new file under `docs/` is
ignored until negated. `git status --short` is silent about ignored files, so
the omission looks like "nothing to commit". ALWAYS `git check-ignore -v <path>`
on a new doc, and if a `git_write commit` reports fewer files than expected,
suspect the ignore rule, not the tool.
Worse instance found in the same sweep: `docs/onboarding/NEW_ENGINEER_HANDBOOK.md`
(1,500+ lines, cited by PRIORITIES and by the CDD stanza) **is not in the repo at
all** — `git show HEAD:docs/onboarding` → `fatal: path exists on disk, but not in
'HEAD'`. `docs/ONBOARDING.md` IS tracked. Two onboarding docs, one of them
invisible to everyone who clones.

**M2. The executor container's interpreter is not the project's interpreter.**
`python -c "import openai"` in the sandbox reports **3.40.0** — that is the
executor image's own `/usr/local/bin/python3` (3.12.15). The project venv holds
**2.54.0**. Worse: `.venv/bin/python` run *inside* the container reports
`ModuleNotFoundError: No module named 'openai'`, because `.venv/bin/python3`
resolves to the container's python 3.13 while the packages sit in `lib/python3.12`.
A phantom missing dependency. **Rule: version claims for the project must be read
from disk evidence — `.venv/lib/python3.X/site-packages/<pkg>-<ver>.dist-info/METADATA`
or `<pkg>/_version.py` — never from `import` inside the sandbox.** Two agents
disagreed (3.40.0 vs 2.54.0) and both were "measuring"; only one was measuring
the project.

**M3. `host_bash` + `network` can be banned mid-session, which severs delivery.**
Observed: `effective_permissions` flipped to `host_bash: banned`,
`network: banned`, `ci: banned` (origin `executor-disk`), partway through a
session that had already pushed five PRs. Consequence: `git_write push` →
"requires network:outbound, but the effective grant is network:banned". Work can
be authored and committed locally but not delivered. Probe `CheckSystem
effective_permissions` BEFORE promising a PR; if banned, say so and hand the
operator the branch + a prepared PR body rather than discovering it at the end.

**M4. Worker token wall recurs at roughly 45 tool calls / ~87k tokens.**
Three spawns this session: 265s/50 calls OK; 306s/46 calls OK; 316s/45 calls cut
mid-job (`restriction_reason: token`, tools reduced to Respond/SummarizeTool).
Cumulative across spawns on the same instance → remedy `spawn(force=True)` for a
fresh budget. Mitigation that works: order the brief as "measure and REPORT
first, then apply edits", and tell the worker to stop writing and report state
when near the wall — a half-written doc is worse than an unapplied edit. Also
order edits by value: the worker that died had done the verification for all four
jobs and applied only the first.

**M5. `git_read` cannot answer history-by-content, and neither can a worker.**
No pickaxe (`-S`); no `git` binary in either the workspace container or the
executor sandbox (measured: `git: command not found`, exit 127; no
`/usr/lib/git-core`). So "when did we remove X" is unanswerable for both the
orchestrator and any worker. Don't brief a worker to `git log -S`.

**M6. `git_read ls_tree` with `path` set prints the tree entry, not its contents.**
`ls_tree(path="docs", treeish="HEAD")` returned the single line `040000 tree …
docs`. `ls_tree(path="docs/", recursive=true)` returns the full file list — use
the trailing slash and `recursive=true`.

**M7. Delegation worked, and its best output was telling me I was wrong.**
Three of my own supplied citations were wrong and workers corrected them:
`agent/core/agent.py:596/:613` (real: `:604`, `:614`, `:956-960`), a sha range
off by one (`:301-317` → `:300-315`), and `agent/startup_health_check.py:294-301`
(the `ALL_CHECKS` dict, not the `__main__` guard, which is `:334-339`). The
pattern that produced the corrections: a brief that says "verify this file:line
before writing it; if it is wrong, correct it and SHOUT", plus asking for
before/after text of every line touched. Without that instruction, a worker
writes whatever the brief says and a wrong number becomes a document.

## 2026-12-01 — ### Gen 72 — the one mistake I made three times in a single ...

### Gen 72 — the one mistake I made three times in a single document (personal)

**Pattern: I generalise from a partial reading, in a blanket clause, and the blanket is
wrong by exactly the rows I did not check.** In `docs/DIRECTION_2026-12-01.md` the same
sentence shape went wrong three times:

1. "eight modules freeze the literal at import time" — the table listed seven modules
   (eight *sites*; one module carries two).
2. "and therefore ignore the override" — false for `agent/_log_root.py`, which reads
   `THOUGHTMACHINE_VAULT_ROOT` at `:29-31` and only falls back at `:32`.
3. "The rest do not read the override at all" — false for
   `thoughtmachine/vault_repair.py:236-239`, same override-then-fallback shape.

Each was caught by a worker only because the brief said "verify every file:line before
writing it, and SHOUT if the brief is wrong". Without that clause all three would have
shipped as authoritative text in a document whose subject is that controls must not
silently become something else.

**Rule adopted.** A quantifier over a list (`all`, `the rest`, `every`, `none`) is a
claim with a count behind it, and the count must be produced by the same instrument that
wrote the surrounding text. Write the per-row measurement FIRST, then phrase the sentence
from the measured table — never phrase the sentence from the rows that happened to be
salient. Where a per-row check is unavailable, the sentence must not quantifier at all:
name the examples and say nothing about the others.

**Corollary for briefs.** "Verify and shout" is the highest-value line I can put in a
brief. It has now corrected, in one session: two of my `agent/core/agent.py` line
citations, a sha range off by one, a `startup_health_check` citation pointing at the
`ALL_CHECKS` dict instead of the `__main__` guard, a C75 census range, and all three
blankets above. Delegation's best output is not code, it is being told I am wrong before
the wrongness becomes a document.

Numbering note: the section below is numbered M16-M23 by the session that wrote it. Those numbers are per-batch, not global — this file already carries `M1-M8` and `M1-M7` batches, and this is a third, independent series.
## M16–M20 — worker-runtime faults measured in gen 72 (dispatch 022/023)

**M16 — a wall-kill leaves a ZOMBIE worker, and the agent cannot kill it.** After
three consecutive `got no reply within 400s` kills, `Worker action=inspect` reported:
`instance_id: 1, has_runtime_handle: true, child_exists: true, child_pid: 675658,
child_alive: true, orphaned: true`, while `CheckSystem running_workers` reported the
SAME worker as `status: killed, alive: true, last_heartbeat: null,
conversation_length: 0`. The process survives the kill; the registration does not.
Every later dispatch therefore goes to a live process that services nothing -> 400 s
hang -> "stopped cooperatively" -> process survives -> repeat. Three wasted calls
(~20 min) before inspecting instead of retrying.
**Field that names it: `orphaned: true`.** Diagnose with `Worker action=inspect` FIRST
when two consecutive dispatches hang; never retry a third time blind.
**Recovery that works (agent-side):** `Worker action=reset` -> `{"status": "reset",
"freed_slot": true, "message": "Worker 'default' was already stopped; state files
removed."}` then spawn. Test the revived runtime with a deliberately tiny job before
trusting it with real work.
**Recovery that does NOT work:** `spawn(force=True)`. It raised
`StaleWorkerFence: registry has recorded a newer epoch (expected epoch=4, observed
epoch=202)` and left a phantom registry entry `default2` with `instance_id: null,
has_runtime_handle: false`. `kill`/`resume` are operator-only, so `reset` is the only
recovery surface the agent owns.

**M17 — the wall is elastic and is NOT the requested timeout.** Requested 120 -> killed
at 125.7 s; requested 240 -> killed at 400 s; requested 300 -> killed at 360 s;
requested 340 -> killed at 402 s; requested 560 -> killed at 360 s. A >600 s request is
REFUSED outright by `agent.config.defaults.HARD_TIMEOUT` (good behaviour — name it).
Practical budget: assume ~300–400 s of wall regardless of what you ask for, and brief
for <=250 s of work.

**M18 — a killed call can still land its writes, so re-read the tree before
concluding "nothing happened".** After a kill, `git status` showed nothing new; minutes
later the SAME command showed `PRIORITIES.md` and `docs/DISPATCH_022_MEASURED.md`
modified. The killed worker's writes post-dated my status read. Consequence: never
re-dispatch a killed worker's task on the strength of one `git status` — and when the
late writes DO appear, read them before committing, because a kill truncates mid-edit.
Both late files turned out complete and correct.

**M19 — per-file pytest LOOPS are what blow the wall; one invocation is the pattern.**
`grep -l ... | while read f; do pytest $f; done` over ~15 files pays ~10-20 s of import
cost each and dies at the wall with nothing reported. `pytest -q file1 file2 ...` costs
one import. `tests/test_container_*.py` = 994 passed, 1 skipped in 70 s in ONE call;
the same coverage as 56 separate calls is unaffordable. When a per-file breakdown is
genuinely required, get it from `-v` tails in a single run, not from a shell loop.

**M20 — two small API traps that cost a call each.** `git_read operation=show_file`
takes **`path`**, not `file_path` (passing `file_path` fails with `path is required for
show_file operation`). `git_write` requires the explicit `operation` key — omitting it
returns a pydantic validation error listing every valid field. Also: repo `log()`
writes to a Rich stderr console and never reaches stdlib `logging`, so any `caplog`
assertion on it is VACUOUS AND GREEN — patch the module's `log` and count calls. That
is a second instance of the counter-not-raise law: a green that cannot fail is not a
pass.

**M21 — the layer of a green must be named.** `host_bash` was banned all session and
the worker's `push` was denied by `network:banned`, so every test run executed inside
the TM container whose `/workspace` is a mount of the repo. Same working-tree bytes,
different interpreter/env — reported as such, never as "passes on host". The operator
must run `git push` and `gh`.

## M22 — `FileSearchTool` output is not file bytes

`FileSearchTool` renders matched text wrapped in `**…**` (display emphasis). A worker that
treats that as literal markdown will fail `ApplyEdits` block-match twice, on text that
looks byte-correct. Cost observed: two failed edits before the third attempt succeeded.
Confirm literal bytes with `sed … | cat -A` or a preview tool before editing markdown that
contains any emphasis. General form of the law: **a tool's rendered output is a view, not
the artifact — never edit against a view.** Same family as "measure at the moment you
depend on it" and as the `caplog`-is-vacuous finding: an instrument that shows you
something other than the thing itself will make you confidently wrong.

## M23 — a regression band scoped by filename prefix is a band scoped by luck

CI went red on `tests/test_wave10a_unavailable_reason.py` after a change to
`tools/container_control.py`, because the local band was `tests/test_container_*.py` —
which excludes `test_wave10a_*` **by construction**. The single group I had explicitly
declared "unverified" in the handoff was the one that failed. Two bands, one green
(994 passed) and one green (1330 passed), both blind to the break.

Rule: scope the band by **what the change touches**, not by what the file is called. For a
changed signature, the correct band is every file that CALLS the changed symbol
(`grep -rn '\.status(' tests/`), not every file whose name shares a prefix. And when a
declared-unverified group is the one that fails, that is not bad luck — it is the band
telling you it was drawn around the wrong thing.

Corollary found in the same pass: a stub that tolerates a keyword (`**kw`) hides a contract
change exactly as well as no test at all. Make stubs take the parameter **explicitly**
(`lambda cid, deep=False:`) and pin the call with `assert_called_once_with(..., deep=True)`.
A stub that merely does not crash is not evidence that the caller asks for the right thing.

## 2026-12-01 — Dispatch tables from a peer agent must be re-derived before ...

Dispatch tables from a peer agent must be re-derived before they are encoded in a tracked doc. Gen 73 / dispatch 024: two of its file:line claims were wrong (agent stream loop is agent.py:1936 with latch :1930-1932, not ~:1883; worker_thread.py:3422-3425 is inside pause(), not a stop/detach path) and one was wrong in our favour (six state sources ARE composed — agent/core/turn_demand.py:78-103 — but the only caller, agent.py:1952, supplies two of six). Method that worked: one read-only worker pass producing claim | verdict (PRESENT/PARTIAL/ABSENT) | file:line | <=3-line quote, with UNMEASURED allowed as an answer; then encode only rows with a root. A doc that copies an unverified table becomes doctrine that cannot be falsified. Sibling trap: `docs/*` is a gitignore catch-all, so a new doc is invisible to `git status` until a `!docs/<FILE>.md` negation line is added — the doc looked written but was unversioned (checked with ls_tree on the commit, not the working tree).

## A computed disposition with no reader is a promise the machine does not keep

`agent/core/turn_demand.py` computes `Demand` + `Disposition` + `DemandSource` for six authorities. Measured: `grep -rn 'Disposition\.'` and `'.disposition'` return ZERO hits outside that file, and the single production caller (`agent.py:1955`, `compose_demand(stop=..., paused=...)`) collapses every source into `halted = True`. So the vocabulary that says "TERMINAL_WITH_REPORT: a report is required" was arithmetically correct and operationally inert. This is why eight tests died silently while "disposing" a report: the disposition was computed and discarded one statement later.

Lesson: when a design doc names a classification (disposition, severity, tier), prove it is LOAD-BEARING by grepping for its readers before building on it. `grep -rn '<EnumName>\.'` is a one-line liveness test for any vocabulary. A classification with no reader is documentation pretending to be control flow — worse than absent, because the doc then cites it as if it were wired.

## Trap: compose_demand precedence inverts the test seam
Precedence is kill > stop > timeout > token_budget > turn_budget > pause. Passing `stop=True` AND `token_budget=True` composes RESUMABLE (stop wins), NOT TERMINAL_WITH_REPORT. A test that wants a budget halt must pass `token_budget=(stop or paused)` and DROP the stop flag.

## Trap: token_budget in compose_demand contradicts the operator ruling
`compose_demand(token_budget=True)` returns `Demand.STOP`. The ruling is that the token ceiling is a RESTRICTION (compaction: Respond + SummarizeTool + write escape) and must never halt. Wiring token_budget into the mid-stream seam therefore silently converts compaction into a halt. Leave it unwired and comment the trap at the call site.

## Test-authoring facts that cost a round trip each
- `make_system_notice(text, kind=...)` WRAPS the text: content becomes `[System Notice: <text>]`, role is `user`, plus `is_system_notification: True` and `metadata['kind']`. So "notice content == detail" fails; assert `detail in content`. Notices are found in history via `(m.get('metadata') or {}).get('kind')`.
- `AgentState.get_allowed_tools()` returns `[]` to mean UNRESTRICTED, so any filter must treat empty as a no-op or it hands the model an empty tool set.
- The agent's mid-stream halt seam only composes from `stop`/`paused`; a budget disposition needs a monkeypatch seam on the module-global `compose_demand` (it is looked up at call time, so `monkeypatch.setattr(agent_module, 'compose_demand', ...)` works).
- `_halt_after(n)` LATCHES true forever; a second generation (report turn) is then killed at its first event. A one-shot variant `_halt_once_after(n)` (true on exactly one poll) is required to test anything after a halt.

## Worker wall discipline (repeated, still the main cost)
The ~120 s wall is consumed BEFORE the first edit if the brief asks for a read phase. Two consecutive calls burned their entire budget reading and returned "no file was modified". Ordering that works: "apply the patch FIRST, then tests, then run, then mutation proof — if wall clock runs short, prioritise apply > test > run > mutation". Also: 118 s requested still gets cut at ~120 s with `cut_by: agent_turn_restriction`, so treat 110 s as the practical ceiling and keep each call to one file edited + one file run.

## 2026-12-02 — Measure the tree before you measure the report; and a doubtful premise must not become a shipped control
**L1. Two instruments or it is a rumour.** The timeout wiring went through: worker reported `73 passed`, and I read the guard line and the new test verbatim off disk before committing — the mutation receipt (`assert 2 == 1` on `interrupted`, the report turn re-halting) is what made the commit message honest rather than hopeful. Contrast the fence: worker claimed 6 applied edits, tree was pristine, and only `git status` in both trees caught it. The difference between the two is not worker quality, it is whether I spent one read verifying.
**L2. A worker that soft-times-out mid-task leaves a tree in an unknown state.** Both timeout events this session left "edits applied, nothing run". Treat a timed-out worker's file claims exactly like a timed-out worker's test claims: unverified, and the destination tree must be re-read before any commit. Better: brief a timeout-prone worker to land *code first, tests second, run third*, and to say plainly what it did not reach — both workers did this well, which is why nothing false got committed.
**L3. When the fix's premise is contested, stop at the doc, not the diff.** The fence fix hung on one unresolved question: which counter restarts, the handle's latched epoch or the persisted registry store? The worker's own note said `_allocate_generation` reads a persisted sidecar — contradicting my KB's "per-process latch". Rather than pick, I parked: branch + a dated decision doc carrying both candidate rules (R1 weaken-and-recover, R2 adopt-and-recover), the F1 consequence of each (a generation-current but unregistered body would dispatch while the operator's view shows another incarnation), and the resume checklist. A permissive fence shipped on a doubtful premise is worse than no fence, because it fails *open* in the one area ranked first (what the user SEES must not lie).
**L4. `_epoch`'s own docstring was the objection I nearly overrode.** "Never re-derived ... a value that drifted with the live worker would make the fence agree with whatever it found." Any fix that has the fence consult the live body must answer that sentence in the same commit or it is re-introducing the exact hole the author documented. Read the docstring of the field you are about to compare against.
**L5. Write-first survives contention.** The fence design existed only in a worker's final message until it was a file with a sha. If the draft had been lost in the tree mix-up, the doc would still have carried it. D1 is not bureaucracy; it is the only reason this session's discarded work is recoverable in one call.

## Worker substrate: measured, 2026-12-03 (Gen 74)

**`Worker(action="reset")` then `spawn` is the clean way to get a fresh worker context.** `Worker(spawn, force=True)` is what leaks server children (8 orphans measured with `ps`: one per force-spawn). A worker instance saturates at ~85-100k tokens and then restricts itself to Respond/SummarizeTool/WorkingDocument; after that every further instruction is wasted. Reset frees the slot and the next spawn gets instance 1 with a clean context. Never force-respawn to "refresh" a worker — reset.

**Worker file tools are rooted at the HOST repo root.** Absolute container paths like `/workspace/...` are refused; use relative paths (`.worktrees/<name>/tools/x.py`). Their shell, however, sees the tree at `/workspace`. Same bytes, two names.

**DockerCodeRunner has a ~30 s DEFAULT command timeout** — a batched recursive grep over /workspace (with .venv) is killed with empty stdout, which is NOT "no hits". Pass an explicit longer timeout, one command per call, and exclude `.venv`/`.worktrees`/`node_modules`.

**pytest in the sandbox:** `/workspace/.venv/bin/python -m pytest` is broken (venv built for 3.12.3, the sandbox `python3` is 3.13.5, so site-packages is invisible). Working incantation: `cd <worktree> && PYTHONPATH=<worktree>:/workspace/.venv/lib/python3.12/site-packages /usr/local/bin/python3 -m pytest <file> -q`.

**`git` is absent inside the worker container.** Any brief that says "commit" or "git status" will fail there; the main session owns git. Worker edits are verified by `git_read status` in the worktree from the main session.

**Two-instrument rule pays for itself.** Dispatched an independent adversarial reviewer (purpose=reviewing, fresh instance) on each finished change: it found 10 real defects in the crash-forensics module (false-death on unreadable boot_id, marker clobbering on pid reuse, 0644 postmortem, swallowed retire failure, unbounded growth) and 5 in the worker-handle fix (a second birth path, an unreachable raise, the loud failure swallowed by `except Exception` → WARNING, non-atomic force loop, a test that could pass with the wiring deleted). Both rounds were worth more than the implementation round.

**A refusal at the wrong layer cries wolf.** Making `ExecutionTracker.register()` refuse every pid-less `subprocess` record would have fired on EVERY tool call, because a `tool_call` event without a pid is a call-START, not a birth. The rule that survived: a record is created only where a child is born; "no child was started" creates no kill-target record and logs once at DEBUG.

**PR bodies** live in `.thoughtmachine/tmp/pr-bodies/<branch>.md`; write them from the same authored text as the commit message (one text, reused verbatim). `git_write push` is refused (network:banned) — pushes and PRs remain the operator's.

## 2026-12-02 — GEN 74 — instruments that lie by name (and two worker-substr...

GEN 74 — instruments that lie by name (and two worker-substrate defects).

1. A `-k` FILTER IS NOT A CENSUS. `pytest tests/ -k "census or inventory or pin or count"` came back 326 passed / 0 failed while `tests/test_tool_host_execution_gate.py` — which owns this repo's spawn census — had TWO red pins, because neither test's NAME contains those tokens (`test_total_tools_spawn_surface_is_three`, `test_debt_entries_name_the_host_run_async_blocker`). The green was real for the tests it selected and worthless as a statement about the census. Rule: to check a guard, run the guard's file by path (or the full suite); never infer a guard's health from a name-matched selection.

2. THE SPAWN CENSUS HAS THREE PINS, NOT ONE. Adding `subprocess.run` to `tools/crash_forensics.py` tripped (a) the undeclared-file assertion, then after declaring it (b) a global pin `total == 3` (now 4, test renamed `..._is_four` — a test named "is_three" asserting 4 is the same lie it guards against), and (c) a literal debt-path set. Per-file count, global total, and set membership must ALL move together. Only `tests/test_tool_host_execution_gate.py` consumes `DECLARATIONS`; no second consumer exists.

3. `policy` vs `debt` in DECLARATIONS is a factual claim, not a mood. `policy` means "refused fail-closed unless the workspace declares allow_host_resources" (precedent: `tools/ci_read_tool.py`). The crash-forensics sysctl read has no such check, so it went in as `debt` with the exit condition named. Gating it on workspace policy would have DELETED the boot identity on unconfigured workspaces — degrading evidence, not gating execution.

4. BROKEN MACHINERY, worker substrate (needs fixing in the original TM workspace):
   - `ApplyEdits` refuses a multi-line find string that starts and ends on whole-line boundaries: "matches only part of line <n> … not a whole line", with a bogus column (12206 on a 740-line file). It appears to model the file as a single line. Workaround used: python string insert in the container + `ast.parse` check. This cost three retries across two turns.
   - `DockerCodeRunner` images have NO `git` binary, so a worker can never run `git status`/`git diff` to confirm what it changed. The orchestrator must always verify the tree itself before committing. Cheap fix: install git in the image, or add a read-only repo-status verb.
   - `/tmp` and `/dev/shm` are mounted `noexec` in the runner, so any test that plants an executable stand-in on PATH cannot work there. Design tests that need no exec: extract the pure part (parse/decide) and pin that; leave the subprocess glue to the platform gate.

5. WHEN AN INSTRUMENT CANNOT RUN, CHANGE THE INSTRUMENT, NOT THE CLAIM. My first portable-test design required a fake `sysctl` on PATH; noexec made it unexecutable and the honest move was to extract `_parse_boottime` and pin the parse (no binary needed) — which then gave a cleaner mutation receipt than the original ever would have.

## 2026-12-03 — the squash-merge tax: measure the COMMIT GRAPH, never the PR page (re-appended: the first copy was wiped by a `reset --hard` in the main checkout)

Stacked PRs + squash merges produce a conflict that looks like a real disagreement and is not. Instance: #557 was squash-merged into dev, so its commit `0c3e1157` is no longer an ANCESTOR of dev though its CONTENT is. #558 (branched on #557) therefore shows "conflict" on every hunk both sides "added" — `<<<<<<< feat/worker-body-visibility / >>>>>>> dev` — when both sides are the same work in different commits.

How to tell the difference, in this order:
1. `git merge-base <dev> <branch>` — if the merge base is BELOW the PR branch's parent, the branch carries commits dev never had. Measured: merge base of dev@87ece62b and #557's tip was `81916b90`, and `42c77565` (a docs commit the branch was built on) was an ancestor of NEITHER dev NOR origin/dev. That is how unrelated content rides into a merge.
2. `git diff --name-only <merge-base> <branch-tip>` — the PR's TRUE changeset. #557 = 7 paths, two of which were not worker work at all (docs/respond-render-audit.md + the .gitignore negation that makes it versionable). The PR page said "worker body records"; only measurement said otherwise.
3. `git rev-parse origin/dev` vs local HEAD — local dev was ONE UNPUSHED COMMIT AHEAD of origin/dev. Merging into "dev" in the UI touches origin/dev, not the tree in front of you.
4. Two-dot `git diff A B` mixes directions and shows dev's own commits as if the branch deleted them. Use merge-base scoping before concluding a branch reverted work.
5. `cat-file commit <sha>` prints the PARENTS. That is how `4944cc1` was cleared: parents `87ece62b` (an unpushed UI fix) + `fe82dd9` (post-#557 dev) — a benign "merge origin/dev into local dev", not a detached-HEAD accident. Reverting it would have orphaned the UI fix.

Resolution rule: keep the PR-BRANCH side of every conflict, because the branch is a SUPERSET (squashed content + its own additions). But resolve by hand ONLY with a gate afterwards — grep for one symbol from EACH side and run the tests. Hand-resolving a merge on code that kills processes, ungated, is how a block silently disappears.

Corollary: when a stacked PR merges, the PR below it must be rebased onto the new dev or its diff silently re-includes the parent's commits.

Delivery corollary: name the rider in the squash message ("also carries docs/X.md + its .gitignore negation from local commit 42c77565, which never reached dev"). Provenance that is not written down is unrecoverable.

WORKTREE corollary (cost us a polluted dev): `worktree_add base=<branch>` CHECKS OUT that branch. To isolate a workstream you must create a new branch FIRST, then a worktree from it — otherwise "work in a worktree" silently means "commit to the shared branch". Always verify: `git branch --show-current` inside the new worktree must name YOUR branch, not the base.

GITIGNORE corollary: `docs/*` is a catch-all. A new doc under `docs/` is INVISIBLE to git until a `!docs/<file>.md` negation is added. A worktree containing only an ignored file reports a CLEAN status — so "status is clean" is not evidence that work was saved. `git add -f` is the wrong fix: it makes the file tracked while every .gitignore-respecting tool (search, globs, lint, agents' own file discovery) still skips it. Prior art to copy: `!docs/DESIGN_STATE_MACHINE.md`, `!docs/respond-render-audit.md`, `!docs/DESIGN_INNER_SIGNALLING.md`.

## 2026-12-03 — the "verify the readers of a renamed signal" probe (cheap, caught nothing twice — keep doing it)

When a change alters the MEANING or TYPE of something other code reads (a flag split into two, a bool return turned into a dataclass), the risk is never the code you edited — it is the reader that now gets a silently *wrong* answer and never errors. Two probes on `fix/pause-control-plane`, ~10s each via worker grep:
1. `_park_event` split into USER PAUSE (`_pause_event`) + PARK: 52 .py refs, only 3 outside the definition file, all prose. Clean.
2. `inject_system_notice` bool -> `NoticeOutcome` (always truthy): 7 production hits, one real consumer, no truthiness coercion. Clean.
Both came back clean, and that is the point: the probe costs a grep and buys the right to say "no silently-wrong reader exists" instead of hoping.

Trap shape to grep for after any type change: `if <call>(`, `not <call>(`, `== True/False`, `is True/False`, `bool(<call>)`.
Deeper lesson (the week's thesis, one more time): a control that cannot do its job must REFUSE LOUDLY or QUEUE, never degrade into silence — three of the four repairs this week (pause, notices, bodies) were the same bug in different clothes: an advisory half that vanished while the binding half kept working correctly, which is worse than neither.

## Worker/tooling measurements (Gen 75, feat/pause-policy-seam)

**Worker turn budget is ~120 s, regardless of `timeout_seconds`.** Spawns requesting 200-300 s were cut at 120-139 s ("agent_turn_restriction"), and one that reported `final` had run 326 s vs a 200 s request. Consequence: a brief that cannot finish in ~2 minutes will lose whatever is last in it. Put the highest-value step FIRST, and split meaty tasks across passes instead of extending the timeout. Always read the diff; a `final` with a soft-timeout shape is not a verified result.

**Container cap does NOT block execution — reuse beats creation.** At 6/6, `DockerCodeRunner` and `ContainerStartTool` both refuse ("Workspace container limit reached (6/6 ...)"), but `ContainerExecTool` against an EXISTING session container ran pytest happily all session. Never conclude "tests cannot run"; probe for an existing container first, and never remove/stop a container to free a slot (that decision belongs to the operator).

**No `git` binary inside the container.** All VCS evidence (status/diff/log) must come from the host-side git tools; in-container work verifies by `sha256sum` + `cp` restores instead.

**pytest output shape:** a project emitting many deprecation warnings will swallow the traceback in a `tail`. Always `-p no:warnings --tb=line`.

**Parallel spawns can fail at dispatch.** Two simultaneous `Worker(spawn)` calls: one landed, one returned `WorkerRuntimeLost: ... failed in the runtime: 'error'` with **`context_ignored`** (the briefing silently never arrived — it looked like the worker rejected the task). `Worker(action="check")` showed it alive with 0 context; a retry succeeded. Recovery: check, then re-spawn. Prefer sequential spawns.

**`git_write commit` file_path shape:** a multi-element array works; a SINGLE-element array is stringified and rejected as `Invalid file path '["x"]' ... pathspec wildcards not allowed`. Pass a plain string when committing one file.

**Attribution technique that paid for itself:** `git_write worktree_add` at the parent commit gives a clean baseline tree; "green on parent, red on HEAD, green again with the mutant flushed out" is the only real causal proof. Removing the worktree afterwards keeps the operator's checkout tidy.

**Switchability recipe (reusable).** To make a design decision flip in one line, a constant alone is not enough — three tests are:
1. AST `Name`-Load count on the constant == 1 (prose naming it cannot inflate the count);
2. the non-default branch pinned explicitly;
3. the DEFAULT exercised UNPINNED plus an explicit value assertion carrying the decision and its date.
Numbers 1 and 3 are what make a flip *loud*. In this session every "configurable" seam initially survived its own mutant (flipping the default left the suite green, and unpinning the duplicate-reply guard left it green) — a mutant that survives means the rule is a rumour, not a safeguard.

**A scoped test run is not a repo-wide one.** Committing on "the files I touched pass" shipped a broken test (`test_pause_reaches_sleep_tool.py::...inside_the_child_process`). A semantic default-flip needs a `-k "<concept>"` sweep across the whole `tests/` tree before the commit, not after.

## Worker and tooling measurements

## 2026-12-05 — 2026-11-25 (Gen 76) · WORKER SLOT TOKEN EXHAUSTION IS UNRECO...

2026-11-25 (Gen 76) · WORKER SLOT TOKEN EXHAUSTION IS UNRECOVERABLE BY THE AGENT. Measured twice, consecutively.
- After ~92k cumulative tokens on one worker slot, tools are stripped to `Respond, SummarizeTool, WorkingDocument`: `Tool 'ContainerExecTool' not allowed. Reason: token.` No read tool, no exec tool, no file edit.
- `Worker(action="spawn", force=True)` does NOT reset the budget. The new instance reported the identical block at 5.7 s elapsed while `token_usage` kept climbing (90,880 -> 92,936). The budget is attached to the WORKER SLOT, not to the conversation/thread. So "respawn fresh" is not a recovery path, and neither is `action='query'`.
- Consequence: once the slot is spent, the session has NO execution instrument left, because the other routes are closed too (`host_bash: banned`, `ci: banned`, container unreachable without exec, container has no git/DNS). Everything degrades to "ask the operator to run it", which spends his time — the exact failure mode the charter ranks most expensive.
- Also note the envelope shape: a token cut reports `cut_by: "agent_turn_restriction"` and `cut.effective_seconds: 300` while `restriction_reason: "token"`, at 13.6 s and 5.7 s elapsed. Time is not the thing that fired; the literal cannot say so (this is §7 item 1 of docs/DESIGN_CONTROL_AUTHORITY.md, reproducing live). And `requested_timeout_seconds` is `null` while I asked for 420 -- the request is silently replaced by the slot's budget and reported as `clamped: false`.
REQUESTED FIX: operator-level reset of the worker slot (restart) must clear the token counter; and a spent slot should REFUSE new dispatches loudly rather than accepting them and returning 5-second "blocked" reports that look like work.

## 2026-12-05 — 2026-11-25 (Gen 76) · CI-visibility channel is closed to the...

2026-11-25 (Gen 76) · CI-visibility channel is closed to the agent, measured turn-by-turn.
- `host_bash` FLAPS between turns. Last turn: `allow` (worker ran gh 2.45.0 + host git). This turn, same worker, verbatim refusal: `Tool requires host_bash:allow, but the effective grant is host_bash:banned (denied by: session grant)`. Any briefing that asserts "host_bash is allowed" is a claim about a past moment — the worker must probe it, and did (D4 worked as designed).
- There is a read-only CI tool (`ci_read`) that would answer `gh run list` / `--log-failed` without a host shell. It is ALSO denied: `requires ci:read, but the effective grant is ci:banned (denied by: session grant)`. This is the broken bit: read-only CI triage currently costs a full host shell, and when the shell flaps shut there is no fallback that is not a full shell.
- Container route is closed for CI work, measured on `audit-probe`: no `git`, no `gh`, `curl` fails DNS (`Could not resolve host: api.github.com`), no GH_TOKEN. So "use the container instead" is not an option for gh/git evidence.
REQUESTED FIX (operator): grant `ci:read` for the session (preferred — read-only, no host shell) or accept that agents cannot observe CI, keeping CI verdicts operator-side. Do not build more workflows that assume the agent can read checks.
- Cost model worth remembering: every push to the PR branch resets 6 workflows x ~15 min. Batch commits (code + doc correction) into ONE push rather than spending a fresh CI cycle per small fix.


## UI legibility: transient system banners are GREY, core context injections are RED (dispatch 069)

Two completely different kinds of text arrive in the same place in the chat UI today, and the UI does not distinguish them:

1. **Core context injections** — the system prompt, a dispatch from the Main agent, a KB/ruling note. These are *contract*: they change what the agent is allowed to do. They must be visually distinct (red / framed), persistent, and never silently scrolled away.
2. **Transient system events** — worker paused, container exited, `git` normalised file modes, a permission grain changed, a slot token hit its wall. These are *status*: they say what the machinery just did. They must be grey toasts — deduped, auto-expiring, cumulative-counted ("3 workers paused") — and **must never be appended to the chat stream**.

Failure mode observed (engineer, dispatch 069): grey banners pile up in the chat stream, push real context out of the window, and are indistinguishable from instructions. A later reader — human or agent — cannot tell which lines are contract and which are an event log. That is the same class of defect as an "upload" watermark on a resumed transcript: the UI is asserting provenance it does not have.

Rule of thumb, cheap enough to apply every time: *if deleting the line would change what the agent may do, it is red and persistent; if it only reports what just happened, it is grey, transient and dedupable.*

Second rule: **one producer of user-visible status per transition.** If a pause is announced by both the REST response and the event bus, the user sees the same event twice and learns to ignore both. Pick one, and make the other silent.

Third rule (same family, from dispatch 069): a long-running transition must not be represented as a dead UI. Pause/stop is a four-boundary distributed transaction (React → FastAPI → Supervisor → Worker → Docker) with no atomicity anywhere, so the button must snap to "Pausing…" immediately and poll, not block on a round trip that may never return.

## 2026-12-07 — Pause/stop control plane ("nervous system") — gen80 session,...

Pause/stop control plane ("nervous system") — gen80 session, measured on dev c128e57c..5941b04f. Full record: docs/gen80-nervous-system-report.md; defects D1-D6: docs/defect-ledger.md.
Six defects: D1 a paused turn persists `content` but drops `reasoning` (agent.py:2664-2668 vs :2048 vs :2679-2680) so a resumed turn cannot recall what it was producing; D2 the resume notice is gated on a one-shot flag (:1617-1619, armed :1540) and never re-reads restriction_reason, unlike the pause nudge (:1572) - so pause->resume->pause injects "Tool calls are allowed." while paused; D3 a mid-stream pause delivers NO notice (the nudge needs pending tool_calls, :1574, and the mid-stream break returns at :2104 before any checkpoint); D4 a paused worker's reply never resolved the caller's future, so the caller waited 420+60 grace+1.05 = 481.05 s and then lost the report (FIXED a3dfae4a); D5 the pause notice reaches the model's context (byte-identical in both main agent and worker) but no operator-visible surface - all three worker_paused sites carry five keys, no text; D6 an interrupted exec reported "NOT killed" as a constant even when the manager's receipt proved the kill ran (FIXED b202751d).
Method lessons, the transferable ones: (1) the operator's screen is an instrument and outranks a code read of one variable - I twice declared "nothing was lost" after checking `content` while the user watched reasoning stream. (2) A missing thing in a transcript is a hypothesis, not a measurement (I claimed no pause notice existed; the code had one, and its GUARD was the defect). (3) Absence is not []: a receipt without a `survivors` key is UNCONFIRMED, never zero survivors. (4) Convert "mystery latency" into arithmetic before theorising: 481.05 s = 420 requested + 60 QUERY_WAIT_GRACE_SECONDS + 1.05 overhead. (5) A constant prose sentence in a tool result is a lie waiting to happen - find its twin (the same sentence existed in docker_code_runner.py, which proved it was copied prose, not an observation). (6) When a probe measures something, it keeps measuring after the dispatcher goes dark: an in-container watcher writing timestamped /proc state to a file beats any read that depends on the caller being alive.
Tooling wrinkle observed: a Worker spawn with timeout_seconds=540 was cut at ~180 s (telemetry cut.effective_seconds 180, cut_by unknown, requested_timeout_seconds null in the envelope) and still delivered its work; treat "status: timeout" envelopes as advice, never as failure, and verify the artifact on disk.

## Provider-layer audit (docs/DESIGN_PROVIDER_LAYER.md, branch docs/provider-layer)

**Web-research techniques that paid off** (all via the sandbox container's curl; host_bash and MCP banned):
- **Capture vendor error envelopes with an unauthenticated POST.** POST to the chat endpoint with a bogus key and you get the real 401/400 body — no credentials needed. Cheapest possible way to pin a schema. Caveat: auth is validated *before* model id, so you cannot observe the unknown-model shape with a bad key.
- **Mintlify docs**: append `.md` to the pretty URL (docs.litellm.ai, docs.anthropic.com, docs.cline.bot). Without it you get 404.
- **Microsoft Learn**: no `.md`/`?download=1`. Fetch `<section>/toc.json` to enumerate exact slugs in one call, and fetch the published **JSON schemas** directly (`developer.microsoft.com/json-schemas/...`) rather than reading schema-generated doc tables. Version-probe by requesting adjacent versions — the 404s are informative (that is how declarative-agent v1.9 / plugin v2.4 were established as newest).
- **JS-rendered docs look like 404s**: openrouter.ai marketing pages, and docs.continue.dev's `/customize/*` returns a 10 KB shell (no `<main>`, no anchors). `/reference` still renders server-side.

**Worker shape that worked for a 4-round research + 3-round writing job**: `purpose=researching|coding`, `style=precise`, `force=true`, ~300 s for research (budget ~28-32 tool calls; expect a token cut near 85k), ~480-540 s for writing. Always state "mark UNVERIFIED rather than guess" explicitly — it produced honest gap lists instead of invention. Give the writer the **evidence file path** (`.thoughtmachine/working_docs/<doc>.json`) instead of pasting evidence into the prompt; the worker can read it and it saves ~20k tokens of prompt.

**Failure mode to design against in writing rounds**: a worker asked for "phases P0-P4 with a specified mapping" silently re-mapped the phases to its own (defensible) ordering and dropped two required phases. Read the output before committing. Fix with a follow-up round scoped to "close these named gaps, touch nothing else" — that recovered cleanly.

**Landing rule that keeps biting**: `.gitignore` has `docs/*`, so every design doc needs its own `!docs/DESIGN_*.md` negation in the same commit. Verify with `git status` (the file must appear as `??`, not be absent) *before* staging. Never `git add -f`.

## 2026-12-05 — live defect: `Worker` refused twice by a token restriction, and the envelope has two shapes

Housekeeping/UI-truth seat. Two dispatch tasks (a doc revision and a new doc) were blocked on two consecutive turns by the same `Worker` error: a token-restriction reason, not a grant and not a timeout. The work was well-specified and a single 94 s spawn executed it once the restriction cleared. Cost: two turns of the orchestrator's context spent re-deriving the same brief, plus one `SummarizeTool` round. Recorded because the failure mode is *not* self-diagnosing — the refusal reads like a permissions problem, so the tempting next move is to re-scope the task or route around it, when the correct move is to wait or to prune context.

### What worked (reuse this)
- `force: true` on a payload-heavy spawn. Worker context accumulates across spawns in a session; without force the previous task's text competes with the new brief.
- One spawn per deliverable, `timeout_seconds: 560` under the documented 600 s ceiling, `style: "precise"`, with the full delta list *and* the explicit "do not touch these files" fence in the same `query`. 94 s / 20 tool calls / 54 k tokens to produce 203 revised lines + a 207-line new doc + a `.gitignore` negation.
- Asking the worker to report **measured** artefacts (`wc -l`, exact heading text, verbatim inserted lines) made the orchestrator's review a diff-read rather than a re-derivation, and it surfaced five places where the existing file contradicted the brief (it named and resolved each instead of silently choosing).
- `meta.struggles` earned its keep: the worker flagged that `FileSearchTool`'s *rendering* doubles `**`, which it had to disprove with `cat -A`. That is a tooling lie that would otherwise be reported as corrupted files.

### DEFECT — the `Worker` result envelope has two incompatible shapes
Same session, same worker, same tool: the first `spawn` returned the worker's JSON at the top level (`content`, `status`, `confidence`, `meta`, `telemetry` all sibling keys). The second `spawn` returned `{"spawned": false, "status": "ready", "response": "<the worker's envelope, JSON-encoded as a STRING>"}` — so `content` had to be parsed out of a string, and `spawned: false` was false (the worker had fully run, 29 s, 24 calls). The third call (`action="query"`) used the same second shape with a `job_id` added. An orchestrator that reads `result["content"]` uniformly gets `None` on half its calls and would then believe the worker returned nothing.
Fix direction: one envelope, always parsed, with a discriminator field; never return the payload as a JSON string; and `spawned` should mean "a new thread was created", which is an orthogonal fact from "a task ran", so it should not sit where readers look for "did work happen".

### Related, same session
`git_read show_file` rejects `file_path` and requires `path` — the error message names the rule ("does not honour file_path"), which is the right error style; worth keeping that phrasing as the template for other argument mismatches.

## P0/S0 provider-layer implementation (branch fix/provider-p0, 2026-12)

**Recon-before-code paid for itself three times.** The audit (written weeks earlier) was wrong on three points that each would have produced a no-op or a wrong fix: (1) the leak surface is **8** sites, not 5 — the three extras are WS-side in `web_ui/backend/server.py`, including `save_provider` echoing the client's payload *verbatim* (`'provider': provider_data`), which leaks the key without touching the registry at all; (2) `TokenCounter.get_model_context_window()` was **dead code** — the live resolver was a duplicate in `tools/workspace/worker_thread.py:3166`; (3) `config_manager.py` does not exist, the 65000/80000 literals live in `agent/config/models.py`, `session_config.py`, `agent/models/worker_definition.py`. Lesson: re-verify path:line claims against current `dev` before briefing a coding worker — a stale line number sends it hunting.

**Also check for an existing precedent before inventing a mechanism.** `agent/config/secret.py` (Secret str subclass + `reveal()`) and `AgentConfig(api_key=Field(exclude=True))` already existed from an earlier wave, with `tests/security/test_api_key_not_logged.py`. The gap was only that the *registry* model (`ProviderProfile`) used neither, and six call sites hand-built dict literals that bypassed the model — so `exclude=True`/Secret alone would NOT have fixed it. The fix that worked: one `public_dict()` view model, every site projects through it, plus a **source-scan test** that fails if a raw `"api_key":` literal reappears in the response modules. Hand-built dicts defeat model-level redaction; grep-style tests are the only durable guard.

**AST-based source scans, not text scans.** A test asserting "the fabricated literal is gone" must scan *code* literals; a raw-text scan fails on the docstring that explains the removal. Cheap, reusable trick.

**Worker round budgeting (measured).** Fresh instance, `style=precise`, `purpose=coding`: S0 slice (8 sites + atomic 0600 write + 10 new tests) = 270 s / 66 tool calls / hit the 85k token wall and still finished. P0 slice = 610 s / 98 tool calls / hard timeout mid-extra-run but all mandated work + suites green. Frontend slice = 577 s / 83 calls, full 903-test suite. Verification sweep = 505 s / 30 calls / 2579 tests. Conclusion: **3 code rounds + 1 verify round** is the right decomposition for a multi-file fix; one round could not have held P0+S0+UI. Tell the worker the priority order explicitly for token-wall partial completion, and always demand exact pass/fail counts *plus* an honest "what I did not run".

**Sandbox facts.** vitest 3.2.7 in the worker container fails to collect anything unless `TMPDIR` points somewhere writable. A worktree has no `node_modules`; symlink it from the main tree (and note a `node_modules` symlink is NOT matched by a `node_modules/` .gitignore rule, so it shows as untracked — never `git add -A` in such a tree).

## Delivery shape, corrected by the operator (Gen 80, 2026-12-07)
Operator's preference, stated directly: **do not write helper scripts for him. Give the few lines inline, write long text to disk.** Reasons he gave: he wants to see what he is doing, and a script hides the commands from him.
Calibration that follows:
- **Short command sequences (<=10 lines)** — inline in chat, he pastes them himself. No wrapper script.
- **Long or repetitive text** (PR bodies, reports, runbooks) — a file on disk, referenced by path. Never a heredoc, never a 90-line chat payload.
- A script is only justified when the thing is genuinely re-runnable and long; even then treat it as a file to hand over, not a convenience wrapper around five commands.
Evidence: the one script I produced for him needed three corrections in 40 minutes (`git rev-parse --short` is single-revision mode and dies on multiple refs; `gh pr view --jq` takes the program as its own value so `-r .state` is invalid; `[ -d "$REPO/.git" ]` is false inside a linked worktree). Three self-inflicted round trips, zero of them about the actual code — the expensive mistakes are the ones that spend his time.

## Authoring a command for the operator is a TOOL SURFACE claim (Gen 82, 2026-12-08)
I handed the operator `gh pr create --branch fix/w4-worker-authority-scope …`. There is no `--branch` flag; it is `-H/--head`. He hit `unknown flag` and had to babysit a failed command — the exact D2/D4 failure mode ("probe the shell, never assume it") applied to the one place I did not apply it: the command *I* author for *him*.

Two errors in one command, only one of them visible:
1. **Invented a flag from memory.** I never probed `gh pr create --help`. D4 says probe capability first; I applied it to my own tool calls all session and not to his.
2. **Assumed the branch existed on the remote.** It did not — I cannot push (credential/egress policy), so a *local* commit is invisible to `gh pr create`. A PR command has three preconditions: the branch is local AND pushed AND the head name matches the remote. I checked none.

**Rule that would have caught both, cheaply:** before putting a command in a message, list its preconditions and measure each with a read-only tool — here: `git_read remote` (origin exists), `git_read rev_parse <branch>` (head = 2ed5b04b), `git_read show_ref refs/remotes/origin/<branch>` (ABSENT ⇒ must push first). Those three reads cost seconds; the failed command cost the operator a turn and his trust in the next command I write.

**Second rule:** if I cannot perform an action myself (push, merge, CI), the handover must state that constraint *in the same message as the command*, not assume he knows. He should not be discovering my permission boundary by hitting it.

**Checklist for any operator-facing command:** (a) does the flag exist — probed, not remembered; (b) do its preconditions hold — each measured; (c) is there a step only he can do (push/merge/CI) — named explicitly; (d) ≤5 lines of why, long text on disk.

## Provider P0/S0 completion — worker-harness lessons (Agent 2)

- **Time is the binding constraint, not tokens.** Rounds that "hang" are almost always long test runs: the full `tests/` tree OOM-kills the ~4 GB worker container at ~5–45 % (`stderr: Killed`, and a piped `| tail` masks it as exit 0). Scope pytest to subdirs/`-k`; always wrap in `timeout N` and pipe to `tail`.
- Full frontend vitest run costs ~400–420 s on this host. Give it its own round with a ≥520 s cap and redirect to a log file, or you lose the summary line to the timeout.
- `vitest` rejects `-q` (CACError); use `--reporter=dot`. Needs `TMPDIR=/workspace/tmp_vt`.
- **Split rounds by surface** (backend commit → frontend commit → payload/plumbing commit) instead of one giant brief. Every split committed cleanly; the two monolithic briefs both blew the wall and returned nothing.
- Demand "report after batch 1" in the brief: a worker that calls Respond early survives a soft timeout; one that saves everything for the end returns silence.
- Docker runner `/tmp` is ephemeral per call — stage intermediate files under `/workspace`.
- Import-time `from x import PROVIDERS_FILE` silently defeats every test that rebinds the store path; read the module attribute at call time.
- Recon before code paid off twice: the operator's "two different provider stores" premise was wrong (one store, a stale WS-pushed frontend slice), and the fix became three small commits instead of a schema migration.
- Committing: stage explicit path lists, then commit with **directory** pathspecs (a deleted file cannot be staged by path in this tool). Never stage `web_ui/frontend/node_modules` (untracked symlink).

## 2026-12-11 — 2026-12-11 · D3 correction: the ceiling CLAMP already exists...

2026-12-11 · D3 correction: the ceiling CLAMP already exists, so only the policy axis is missing. My handoff described "legacy sessions above the workspace ceiling: clamp on read" as a decision to BUILD. A read-only census (worker) plus my own read refuted it: `security/security_gate.py:310 apply_workspace_ceiling(workspace_permissions, session_permissions)` caps every grain, returns a NEW dict (never writes back), emits the canonical level token, has per-scale handling for host_bash (banned<ask<allow), mcp (banned<connect<full) and the boolean container grain, fail-closes a known resource with an unknown ceiling value, and warns loudly instead of silently skipping an unmapped ceiling resource (the historical `ci` hole). It is called on the authorisation path via `cap()` :568 body :587, from `get_effective_permissions` :1285 (`capped = cap(raw, workspace_permissions)`), reached from `agent/core/tool_executor.py:815` (disk mode) / `:829` (id-less fail-closed). Excess is classified, not repaired: REASON_SESSION_EXCEEDS_WORKSPACE_CEILING :934-941, classifier :1002-1008. LESSON: an approved DECISION is not evidence the code lacks it — measure before scheduling work, or you build a second clamp next to a good one. Remaining D3 scope is therefore the second axis only: `{grain: {level, policy}}` with policy allow|ask|deny, ~60 grain-keyed access sites (security_gate 34, tool_executor 6, config_manager 4, permission_store 5, sandboxed_execution 5, ConfigPanel.jsx 6).

## 2026-12-11 — 2026-12-11 · BRANCH COLLISION, second instance, now with a r...

2026-12-11 · BRANCH COLLISION, second instance, now with a reflog receipt. `git reflog dev` shows: `dev@{84ccf593 15:02 +0100 pull: Fast-forward}` followed by `dev@{eac77140 15:30 +0100 commit: docs: measure the Gen 70 dispatch list and the signalling state}`. So a docs commit that belongs to branch `docs/signalling-state-2026-12-11` was made while HEAD was on local `dev`, moving dev one commit ahead of origin/dev with UNMERGED work. Consequence the operator saw: `git pull` on dev refuses with "Your branch and 'origin/dev' have diverged, and have 1 and 2 different commits each" — and the refusal is CORRECT, not a bug. Nothing was lost because the feature branch was created at that sha (`branch_create(base=<sha>, ...)`), which is exactly why the pattern "if a commit lands wrong, re-label with branch_create(base=sha)" exists. RECOVERY (operator lane, safe): `git checkout -B dev origin/dev`, or `git reset --hard origin/dev` if the dirty KB file is expendable. RULE REINFORCED: before ANY commit, the branch the commit lands on is global mutable state shared by four agents; a commit output that names the branch is the receipt, and HEAD must be verified rather than assumed. Corollary: dev should never be the checked-out branch during agent work — park on a scratch branch.

## 2026-12-11 — **The two-copy path trap (Agent 2, Gen 70).** `/workspace/we...

**The two-copy path trap (Agent 2, Gen 70).** `/workspace/web_ui/...` and `/workspace/wt/<branch>/web_ui/...` are SEPARATE copies with identical content (different inodes). A worker told to edit "web_ui/frontend/..." from a worktree session can write to the MAIN checkout instead, run vitest there, and report a green suite with the worktree untouched. Mitigation that worked: require every edit to go through the worktree-prefixed path, verify with `git_read status`/`diff` against `working_dir=<worktree>` before believing any receipt, and have the worker state which cwd it ran vitest from. Also: `git_read show_file` takes `path=`, NOT `file_path=` (file_path errors with "does not honour file_path").

## 2026-12-11 — 2026-12-11 · Receipts must name their instrument, not just t...

2026-12-11 · Receipts must name their instrument, not just their result. A PR body was drafted by the worker whose Receipts table said "NOT MEASURED" for the commit state, because its container has no `git` binary. The main agent had ALREADY measured that exact fact via TOOL:git_read (host-side). Publishing the gap understated the truth; the fix was one row replacement naming the instrument. Second trap in the same table: the section intro said "Measured in the workspace container" while one row came from the host — a scope line broader than its contents is a lie even when every individual row is true. Rule: every receipts table gets a per-row instrument/root, and the intro must not claim a single scope. Also: worker shells have no git and no host_bash, so any git-state claim in a deliverable must be measured by the main agent and handed to the worker as a fact, never asked of the worker.

## 2026-12-11 — 2026-12-11 · A long-lived worker instance loses its EXECUTIO...

2026-12-11 · A long-lived worker instance loses its EXECUTION tools at a token threshold, and it loses them mid-task, silently enough to be dangerous. Observed: instance 1 of the default worker had accumulated ~500 tool calls across a session; at 89k tokens its DockerCodeRunner was gated off ("DockerCodeRunner disallowed at critical token threshold"), restriction_reason="token", cut_by="agent_turn_restriction". Status came back "progress"/"low", meta.blocked_by named the runner, and files_modified was empty — the worker was honest, but a less careful one would have reported the edit as done. Symptom to watch: a worker answers with a PENDING edit described in prose, plus sha256/test receipts marked NOT MEASURED. The rule: a worker that must WRITE or RUN something needs a context with room to execute, so when an instance has been through many turns, spawn a FRESH one (force=True) with the exact strings and the exact commands rather than querying the old one. Fresh instance for the same task: 11 tool calls, 21k tokens, edit applied and test run in 68s. Also learned: the worker's /tmp does not persist between DockerCodeRunner calls (each call gets a fresh container), so a script written in one call and run in the next fails with "No such file" — write and run in ONE invocation. And: worker briefs must not carry file paths I inferred rather than measured. I briefed "the function lives in notice_delivery.py"; the method is actually WebAgentBridge.drain_pending_notices in web_ui/backend/bridge.py — the worker caught it and stopped rather than inventing. Good worker behaviour, caused by my sloppy brief.

## Worktree path hazard + honest test headers (Agent 2, Gen 70)

**The hazard, hit twice.** Host-side file-edit tools resolve repo-relative paths against the MAIN checkout (`/workspace/...` == the operator's `ThoughtMachine-dev`), NOT the git worktree. A worker told to edit `web_ui/frontend/x.jsx` with cwd `/workspace/wt/<name>/web_ui/frontend` silently wrote to the main checkout instead — no error, no warning. It self-caught it by grepping the edited text from inside its container (which sees the same tree) and finding it absent, then reverted and re-applied with the `wt/<name>/` prefix.

Rule: when delegating any worktree edit, (1) instruct the worker to prefix paths with `wt/<name>/`, and (2) require it to *prove the landing spot* — grep the worktree copy for the new text AND grep `/workspace/...` to confirm the new text is NOT there. After any worker edit, I check `git_read status` on BOTH `working_dir=/workspace/wt/<name>` (expect the change) and `working_dir=/workspace` (expect NO change to the same file). Untracked `wt/` in the main checkout's status is normal.

**Lying test headers are a real defect class here, and they are cheap to catch.** Two frontend test files claimed an executed-passing status with the wrong count: `SessionTab.test.jsx` said "25/25 tests green" (actual 54, all passing) while an inline note 1100 lines below said the newest tests were "added but NOT executed — this checkout has no node_modules"; `SessionWorkerIsolation.test.jsx` said "3/3" (actual 5, the count predating a second `describe`). Neither claim could be trusted, and one was flatly false. Verified by running the files for real (17s and 5s), then corrected the counts to the measured values.

Rule: a test file's status header is a claim, not evidence — before repeating an "N/N green" number in a report or using it as the basis for another task, run that file. Grep pattern that finds these claims: `grep -rn -E "(STATUS:.*(PASSING|GREEN|EXECUTED)|tests green|[0-9]+/[0-9]+ tests|not yet executed|could not be run|predicted)" src/`. When correcting one, do not write machine-specific facts (absolute paths, symlink targets) into the new claim — it must stay true in any checkout.

**Worker-parameter note.** `Worker(action="query")` requires the task in `worker_query`; putting the task text in `context.query` instead is silently ignored (context is prepended as briefing only) — I hit this once and the worker received the literal string I had left in `worker_query`. Keep `context` for briefing and `worker_query` for the task. Also: the default worker is strong on *evidence discipline* when told explicitly to derive facts from the repo rather than guess ("do not invent a mapping between a tool name and what it does; show file:line evidence") — it produced a sourced argument-key table and deliberately declined to map keys it could not confirm.

## 2026-12-12 — 2026-12-12 — A deprecation warning keyed on raw-input PRESEN...

2026-12-12 — A deprecation warning keyed on raw-input PRESENCE plus a model that re-serialises its own default = a permanent, unfalsifiable warning. Case: `WorkerDefinition.permission_footprint` defaulted to `{}`; the warn helper keys on `key in data and data[key] is not None` (correctly — by value a defaulted `{}` and a declared `{}` are identical), but `model_dump()` emits the default, so four `workers.json` writers re-supplied it and every reload warned forever. Fix at the WRITE path (pop when falsy, keep a declared value verbatim), NOT with `Field(exclude=True)` — that also hides a DECLARED value, silently erasing a stored cap on the next edit (a behaviour change smuggled into an inert slice). Rule of thumb: exclusion is a serialisation contract, suppression-at-persistence is a data-migration act; pick the one whose blast radius matches the slice. Also: the worker reported "6 `##` sections" for a file it had written correctly with 8 — prose counts are declarations, the bytes are the measurement; read the file.

## 2026-12-12 — **Demand a call-chain trace before believing a worker's data...

**Demand a call-chain trace before believing a worker's data-flow claim.** While removing the worker "Permission Footprint (JSON)" textarea, the worker confidently reported the field was still supplied on save by `store/workspaceStore.js` `toBackendWorker()` and therefore the branch was safe. It was wrong: `WorkerFormModal` builds its own payload and posts it with a bare `fetch` (`WorkerManagementPanel.jsx:1247`) — the store's save loop is a separate, unreachable path. The difference decided the whole PR: with the key gone, every create/edit returns 422 against a schema that requires it. A follow-up *read-only* query asking four numbered questions ("trace the path end to end, quote the builder of the final request body, verdict: does it still validate?") produced the correction unprompted. Cheap technique, use it whenever a change depends on "something else will supply that value".

## 2026-12-12 — 2026-12-12 — Deleting a permission layer safely is FIVE jobs...

2026-12-12 — Deleting a permission layer safely is FIVE jobs, not one, and they must not be collapsed: (1) deprecate/tolerate, (2) stop honouring at the gate, (3) stop honouring in the runtime (thread/spawn), (4) delete the field + prove legacy data still loads, (5) delete the UI that offers it. Skipping (5) creates an F1 lie: a control the user can see and edit that changes nothing. Skipping (4)'s proof risks bricking user data — and the proof must come from an OUTSIDE probe, not the model's own test file: the checks that mattered were "legacy dict loads with exactly one IGNORED warning", "no attribute and no dumped key survives (so it cannot be re-supplied)", and the CONTROL "a genuinely unknown key still raises extra_forbidden" — without that control you cannot tell a safe migration from having silently disabled validation. Also: a pydantic `extra='forbid'` model needs the key stripped in a `mode='before'` validator (from a COPY, never the caller's dict), and pinned-set consistency tests (`test_config_respawn_single_source`) are the ones that break on a field deletion — they break loudly and correctly. Worker scheduling learned: turn cap ~95 tool calls and/or ~85k tokens; a 9-minute vitest run eats an entire turn, so budget a long test command as its own turn. Verification-only spawns (12-18 tool calls) are the cheapest reliable instrument and should be preferred over re-querying a saturated instance.

## 2026-12-12 — Gen 70 (Agent 2) — three repeatable traps found while shippi...

Gen 70 (Agent 2) — three repeatable traps found while shipping the permissions-notice fix and the two-axis design doc.

1. **Shared-vocabulary edits need the consumer suites, not just the edited module's tests.** Adding `ci` to `SESSION_RESOURCE_VOCAB` and four keys to `PILL_COLORS` silently changes `getPill()` output for `allow`/`connect`/`use`/`outbound` in every component that renders pills. The worker ran only the three obvious suites (36 + 42 green) — the 12 consumer suites (SessionSidebar, WorkerManagementPanel ×6, ConfigPanel ×4, WorkspaceDetailPagePermissions) were never run until I demanded them: 149/149 green, no fixes needed. Cheap insurance; ask for it up front whenever a `data/` module changes.

2. **`docs/*` is a gitignore catch-all; a new doc is INVISIBLE to git until whitelisted.** `.gitignore:146` ignores `docs/*` and every shipped doc carries its own `!docs/<file>` negation with a "ships with the repo / would vanish on the next clone" comment. A worker can write a perfect design doc and `git status` will show nothing. Check `git status` after any doc creation; prefer the negation line over `git add -f`, since `-f` gets lost on the next clone.

3. **A design doc must be committed on a branch whose tree contains the code it cites.** The two-axis doc cites `PermissionsNotice.jsx` line numbers; that file only exists after f8f33d90, so basing the doc on 7dd8110d would have made every citation a lie. Stacked the docs branch on the notice branch instead (docs/permission-two-axis-prep ← feat/permissions-notice-human-readable). Also: when a worker rewrites a doc iteratively, re-verify its own citations — 4 of them had drifted within one session.

Also banked: `web_ui/frontend/node_modules` is a *symlink*, and `node_modules/` (trailing slash) does not match a symlink, so it shows as `??` in worktree status. Harmless here (inside the untracked `wt/`), but do not commit it — commit with explicit file paths.

## 2026-12-12 — Receipt for the footprint-removal re-cut: 637→636 security-test delta accounted for, schema equality semantics, deprecation mechanism via logging, cheap vite-build whole-program check.

2026-12-12 · worker permission footprint removal — RECEIPT (re-cut branch, hand-resolved cherry-pick)

TREE MEASURED: `feat/no-worker-footprint-b2` = `ecd10398` → `f878a397` → `009e8bbf` (= dev at the time). Linear, tree clean. 36 paths vs dev.

BRANCH-COUNT DELTA, do not re-derive: `tests/security/` went 637 passed → **636 passed, 30 skipped**. Cause measured, not inferred: `tests/security/test_ceiling_denial_messages.py` had TWO tests in `TestWorkerFootprintAttribution` (`test_footprint_denial_is_not_attributed_to_ceiling` + `test_footprint_allows_write_ceiling_gets_the_blame`); the change merges them into ONE `test_ceiling_takes_the_blame_in_a_worker_context` with the same setup, plus new negatives `assert "footprint" not in msg.lower()` / `assert "worker permission" not in msg.lower()`. Net −1 test, coverage stricter. A future reader seeing 637 in one commit message and 636 in another should stop here.

SCHEMA EQUIVALENCE: `resources/worker_definition_schema.json` == `WorkerDefinition.model_json_schema()` **as objects (True)**, NOT byte-identical: file 5726 B vs `json.dumps(indent=2)` 5725 B — the file ends with a trailing newline, dump does not; `difflib` diff 0 lines. 15 properties in each, no footprint key in either. A test asserting byte equality would fail; object equality passes.

DEPRECATION MECHANISM: the "warning" is a **logging** record on logger `agent.models.worker_definition` (level WARNING), NOT `warnings.warn` — `warnings.catch_warnings(record=True)` captures 0. caplog tests are correct. Validator is module helper `ignore_permission_footprint` (`agent/models/worker_definition.py:30`), registered as `_ignore_permission_footprint` with mode **`before`** on BOTH `WorkerDefinition` and `AgentConfig`. Negative control PASSES: `AgentConfig` with a genuinely unknown key still raises `ValidationError(extra_forbidden)`; the hook does not eat arbitrary keys.

F1 HAZARD FOUND (pre-existing, still open): `WorkerDefinition.model_config` has `populate_by_name=True` but **no `extra='forbid'`** — an unknown/misspelled key in a worker definition file is silently ignored, while `AgentConfig` forbids it. A control that does not exist can therefore look present. Worth a ticket before the next manifest/envelope work.

CHEAPEST WHOLE-PROGRAM CHECK (use it before any test suite): `cd web_ui/frontend && npx --no-install vite build` — ~20 s, `355 modules transformed`, exit 0. Unresolved-import errors surface here, so after a deletion that touches stores/props this single command answers "does anything still import a removed symbol". Pairs with a token grep (here: `workerPermissions`, `permission_footprint`, `worker_permissions`, case-insensitive `footprint` → all 0 in `web_ui/frontend/src`).

VITEST TRAP: the default reporter buffers `Test Files / Tests / Duration` to the END, so a run cut at a deadline yields per-file ✓ lines but **no total**. If a partial total is needed, use `--reporter=json --outputFile=<path>`; otherwise budget ≥450 s for `src/components` and never quote a total you did not see printed.

WORKER-CONTEXT TRAP: spawning a task onto the existing instance (instance_id 1) after a long prior turn means the worker may have summarised away the exact file list it was given; it then cannot produce a per-module table and honestly refuses to invent one. Ask for per-module counts in the FIRST message, or accept the aggregate.

## 2026-12-12 — **Ask the worker to verify citations; it caught me.** On the...

**Ask the worker to verify citations; it caught me.** On the dead-hub-relay ticket I read `App.jsx` 558-590, counted comment lines by hand, and told the worker to change a citation from `App.jsx:568` to `:569`. It refused, showed `567 = const sid`, `568 = if (!sid) break`, `569 = rawState`, and suggested I had read the `/workspace` main checkout instead of the `/workspace/wt/live-view-observe-only` worktree. It was right; my measurement was off by one. Two things worth keeping: (1) a worker that pushes back with file:line evidence is doing its job — do not re-assert, re-derive; (2) reading a line range through `show_file` returns content with NO line numbers, so counting from `line_start` by hand is exactly how this error happened. If a citation matters, have the worker read the window and state the line numbers explicitly rather than deriving them from a range I requested.

**The same query produced real value beyond the fix:** asked only to check the one citation, the worker audited all 30 and found 8 that had drifted — because its own inserted comment blocks (`+11` header, `+5` above the describe, `+10` above the QueryBar blocks) shifted the line numbers the ticket pointed at. Documenting line numbers and editing the same files is self-defeating unless you re-derive citations after the edit. Cite by content or re-verify last.

## A guard that pins the data but not the sentence describing it leaves the sentence free to lie (2026-12-13)

The door-inventory guard was written precisely because `host_port.py`'s docstring had lied for a long time. It pinned the eight-row `INVENTORY` table in BOTH directions (new door unlisted → fail; stale line → fail) and banned three refuted phrases. Green, 21 tests.

The docstring still opened with **"The tree has three doors"** — over a table listing eight. The guard had pinned the data and left the one-line summary that readers actually trust completely unmeasured. Found not by CI but by a worker reading the file to quote it.

**Rule.** When you pin a table, pin the prose that summarises it in the same commit — the count sentence is a claim like any other, and it is the one a reader will believe without counting. The fix that generalises: parse numeric `<count> <noun>` claims out of the prose, assert each against `len(DATA)`, and require at least one such claim to EXIST (a docstring with no count makes the guard blind). Then add a **control** that feeds the pre-fix sentence to the helper and asserts it yields the old wrong number — a guard that cannot fail on its own defect is not a guard.

## Measure the behaviour, not the keyword — negative universals rot fastest (same session)

A rewrite produced the sentence *"No `shell=True` appears at any of the eight spawn sites."* True of the **keyword**, false of the **behaviour**: one door forwards the caller's `shell=` flag (`host_port.py:883` from `host_run`'s own parameter), and a caller passed `shell=True`. The sentence immediately after it also named two modules as passing `shell=True` when neither passed a `shell` kwarg at all (only `tools/host_bash_tool.py:326` did).

Both were caught by asking for an AST audit of the eight spawn sites rather than trusting the sentence. **Rule: a negative universal is a measurement, not an observation** — either cite the sweep that established it (method + scope) or don't write it. And when a doc's own next sentence contradicts a claim, that is drift happening in front of you; stop and measure before committing.

## Corollary for docs about invariants
Two sections of the same doc cited TWO different locations for the same symbol (`host_run_async` at `:854-880` in §12, `:936` in the freshly-measured §7) after only one was corrected. A doc that contradicts itself costs more trust than a doc that is simply stale — when you re-measure one citation, sweep the file for the same symbol and fix them together.

## Lessons

## 2026-12-13 — **A worktree can move HEAD between my read and my commit — v...

**A worktree can move HEAD between my read and my commit — verify the BRANCH, not just the base.** I read the diff, then committed, and git answered `[dev f5f32559]`: the operator had switched the shared worktree to `dev` after I measured. The base commit was right (afc0d8ec), so a check of "is dev still afc0d8ec?" would have passed while the commit still landed on the wrong ref. Commit output names the branch in square brackets — read it, and if it is not the intended one, fork the commit onto the right branch immediately (branch_create at HEAD + checkout) and TELL the operator the ref that now needs moving, because moving `dev` back is his lane and my tools have no reset/-f. Recovery cost was two calls; the cost of not noticing is a commit published on the wrong branch by someone else.

## Worker control vocabulary / UI truthfulness

## 2026-12-16 — [MEASURED] **UI label must match the backend effect, not the...

[MEASURED] **UI label must match the backend effect, not the intent (A2, "Stop" IS "Detach")** — branch `fix/a2-worker-control-split` @ 195f6879 (worktree /workspace/.worktrees/ui-lane, off dev bd1b6e6a): 7 files, 5 test files / 67 tests green.
Finding: `WorkerManagementPanel` row button "Stop" POSTs `/workers/{name}/stop`, which the backend services with `_stop_worker_instance(..., terminate=False)` — it parks the instance as detached and keeps its queue. Sitting next to a genuine Kill button (`terminate=True`), the label read as termination. Fix was a vocabulary rename (Stop→Detach, Stop All Workers→Detach All Workers, Stop All→Detach All) plus `workerRespawnPlan` requires_respawn state going `'Apply & Kill Worker'`/`killAfterApply:true` → `'Apply config'`/`killAfterApply:false` so the `/kill` POST after a config apply is unreachable. `StopAllConfirm` gained `count`+`sessionScoped` props so the dialog states the real blast radius ("Detach 1 worker instance in this session?") instead of claiming workspace scope while the request body is session-scoped.
Reusable method: for any "the UI lies" dispatch, first build the handler→URL→backend-effect table (grep the route, then the `terminate=` flag / command.json action) BEFORE touching copy. Also grep the *other* components for the same label — a `SessionSidebar` per-worker button carried the identical stale `Stop` and was the only remaining red (4 tests) after the panel was done.
Open items flagged, not fixed: `handleStopAll`:1029 optimistically marks every row `detached` and ignores the per-worker result list the backend returns; `SessionSidebar` `WORKER_STATUS_COLORS` keys on `stopped` and renders the raw status token, so a detached worker shows the literal text `stopped`.
Worker params that worked: fresh `Worker(action="spawn", force=True)` per chunk at the 120 s cap; a warm worker at 25–30k tokens was fine for a follow-up `action="query"` — and `action="query"` REQUIRES the `worker_query` field (`context={"query":...}` alone is rejected: "worker_query is required"). A tests-only mandate on a relabel task stops one line short: the label lives in source, so give the label grep to the SAME worker or expect one more turn.
git_read traps re-confirmed: `show` ignores `max_count`; `format` is fed to `--pretty` (so `format="stat"` fails "invalid --pretty format"); `log` rejects `format`. Use plain `operation=log max_count=N` for the short-stat.


## 2026-12-17 — [MEASURED] Asserting "component never fetches X" fails when ...

[MEASURED] Asserting "component never fetches X" fails when a SHARED store loader fetches X: useWorkspaceStore.fetchWorkspaceConfig(id) loads /api/health/containers AND /api/workspace/{id}/containers in its Promise.all for every workspace load. A "never fetched" assertion must be written as a COUNT (exactly one call, from the shared loader) or scoped to a repeated-poll check, not as "no URL contains /containers" (also false-positives on /api/health/containers). Also: `2>&1 | tail -N` makes EXIT_PIPE report tail's status, so read the vitest summary lines, not the exit code.

## 2026-12-17 — [MEASURED] jsdom never loads styles.css, so inline-style→CSS moves break toHaveStyle tests (UI slice 2 @39ef31a6)

[MEASURED] Moving an inline style into CSS breaks jsdom tests: vitest+jsdom never loads styles.css, so `getComputedStyle(el).X` / `toHaveStyle({...})` on a relocated declaration becomes '' or fails. Grep the WHOLE test tree for `getComputedStyle|toHaveStyle` before any inline-style→class/CSS move (UI slice 2 @39ef31a6; WorkerManagementPanelHierarchy.test.jsx:223 was missed by targeted greps).
[MEASURED] The honest replacement is a class assertion (`toHaveClass('container-row--worker')`), including NEGATIVE ones (`not.toHaveClass`); keep the intent, don't delete the test.
[MEASURED] DockerCodeRunner containers are ephemeral per call: /tmp written in one worker call is gone in the next -> write log, capture exit, tail in ONE shell sequence. `git` is absent inside the container (use host-side git_read).
[MEASURED] `| tail` masks exit status in dash -> `cmd > /tmp/x 2>&1 ; echo EXIT=$? ; tail /tmp/x`.
[MEASURED] Worktree frontend tests need `ln -sfn /workspace/web_ui/frontend/node_modules node_modules`; remove the symlink before committing or it shows as a dirty path.

## 2026-12-18 — [MEASURED] Closing a wide vitest sweep in the frontend workt...

[MEASURED] Closing a wide vitest sweep in the frontend worktree: `npx vitest run <filters>` takes POSITIONAL FILTERS that are SUBSTRING matches on the test file path, so one filter like `WorkerManagementPanel` or `WorkspaceDetailPage` expands to 3-5 files and a batch you thought was 5 files becomes 12. Keep each run to <=7 real files inside `timeout 90`. Use `--reporter=basic` (NOT `--reporter=dot`): basic prints one line per completed file, so a `timeout` kill (EXIT=124) still tells you which files passed and lets `grep -E '×|✗|FAIL|AssertionError'` prove nothing failed before the kill. `--reporter=dot` emits nothing per file and a killed run teaches you nothing. Measured: 8 sidebar files 76s, 4 files (WorkspaceSelector 25 tests alone took 18s) 58s, 7 files 73s, 5 files 51s; a 12-file batch was killed at 100s.

## 2026-12-19 — UI slice 4 (session resource rows) + container vitest gotchas

[MEASURED] A fresh worktree has no `web_ui/frontend/node_modules`; vitest needs `ln -sfn /workspace/web_ui/frontend/node_modules node_modules` inside the worktree (gitignored in the sibling worktrees; it shows as untracked `??` in `git status` here, so never stage it).
[MEASURED] Container `TMPDIR` defaults to `/var/tmp`, which sits on the agent-executor read-only rootfs; vitest dies with `ENOENT: mkdir '/var/tmp/<random>/web'`. Run every vitest command as `TMPDIR=/tmp npm test ...`.
[MEASURED] `pgrep -f vitest` is NOT a completion probe in ContainerExecTool: it self-matches the wrapper `/bin/sh -c` line AND matches an unreaped `<defunct>` vitest zombie, so it prints RUNNING forever. Reliable signal = the presence of the vitest summary block (`Test Files` / `Duration`) at the end of the redirected log, plus a stable `grep -cE '^ *✓ src/'` count.
[MEASURED] The full frontend suite is serial (`fileParallelism: false`) and takes ~260 s for 93 files — longer than any worker turn cap. Run it with `nohup ... > /tmp/vitest-<slice>.log 2>&1 &` inside the container and poll the log in a separate short spawn.
[MEASURED] A Host-file-tool blind spot: host Glob/ReadFile cannot see `/workspace/.worktrees/...`; every read/write inside a worktree must go through ContainerExecTool python against the mounted /workspace.
[MEASURED] WorkingDocument `action=read` returns only a truncated preview of a long section; a worker that needs a full stored script must read `.thoughtmachine/working_docs/<doc_id>.json` directly.
[MEASURED] JSX text does not interpret `\uXXXX` escapes — use `{'\u2026'}` in JSX text, but plain `\u2026` inside a JS string literal.


## 2026-12-19 — [MEASURED] PR-opening protocol for Agent 2 (operator instruc...

[MEASURED] PR-opening protocol for Agent 2 (operator instruction, re-stated 2026-12-19): PR bodies are written to DISK as files under `.thoughtmachine/tmp/<slug>.md` (a worker does it with python, UTF-8, `\n`, no heredoc), then the agent hands the operator the exact `git push -u origin <branch>` + `gh pr create --base dev --head <branch> --title ... --body-file .thoughtmachine/tmp/<slug>.md` bash commands. Reason: `git_write push` from the primary checkout refuses in-session ("no git credential is configured … TM_GIT_ASKPASS_SECRET"), so pushing and PR creation are the operator's steps; `--body-file` keeps the body out of the shell entirely. Add the label in a separate additive step (`gh pr edit <branch> --add-label agent:2 || true`) because `gh pr create --label` fails the whole call if the label does not exist. Guard re-creation with `gh pr list --head <branch> --state open --json number,title,url` — a second `gh pr create` for an existing head errors.

## 2026-12-19 — [MEASURED] Badge slice (branch feat/host-bash-badge-state, c...

[MEASURED] Badge slice (branch feat/host-bash-badge-state, commit b8868910, base dev ba6d4ae6, 13 files +831/-20): shipping a bool `host_resource_veto` would have been WRONG — the veto site in security_gate.get_effective_permissions fires for every non-refusal grant, so `ask` + switch off is also vetoed and overwritten to host_bash="banned"; a bool cannot tell allow-vetoed from ask-vetoed. Fix: `_mark_host_resource_veto` records the PRE-veto grant in a new __slots__ attr `_host_resource_veto_grant`, and security_gate.host_bash_state(effective) -> 'live'|'armed'|'off' is the ONE computation, emitted as a TOP-LEVEL sibling key `host_bash_state` (never inside the permissions dict, which is the permission vocabulary and is iterated) on: the permissions_changed frame, session_routes._ceiling_provenance (GET body + PUT response), the 5 config_changed sites in server.py, and bridge.apply_config. Frontend: useStore sessionConfigs[].hostBashState (reset by receiveSessionLoaded; patched by receiveConfigChanged/receivePermissionsChanged; KEPT when the key is absent); ConfigPanel forwards the sibling from BOTH its GET and PUT echoes or a fresh tab sits on the fallback rule; absent state falls back to the old grant-only rule (red). Tests: backend test_permission_routes.py::TestHostBashState (5), frontend 118 passed (SessionTab 63, ConfigPanel 55).

## 2026-12-21 — [MEASURED] Session permission writes: the ENTRY MAP is the c...

[MEASURED] Session permission writes: the ENTRY MAP is the canonical PUT shape. web_ui/backend/session_routes.py:857-890 is branch (2a) — any value dict that is not a legacy {level,policy} pair is validated against ENTRY_VOCAB/ENTRY_POLICIES (repo-root security/resource_catalog.py:153/:220) and read through normalize_session_grant; branch (2b) (:901-905) is the two-axis parse where refuse_ask_policy() refuses the POLICY AXIS 'ask' by name. Entry maps never reach (2b).
[MEASURED] Entry-map policy 'ask' is ACCEPTED by PUT /api/session/{id}/permissions (200, stored verbatim): ENTRY_POLICIES = ("deny","ask","allow"); normalize_session_grant (security/resource_catalog.py:611-646) passes any member of ENTRY_POLICIES through verbatim; SessionPermissions/coerce_session_permissions (thoughtmachine/security.py:128, :391-478) migrate a legacy scalar "ask" to {entry:"ask"} rather than refusing. Pinned by web_ui/backend/tests/test_permission_routes.py:1904-1926 test_put_entry_map_ask_policy_is_stored_not_refused.
[MEASURED] ask_meaningful is NOT enforced on the permission WRITE path — it is a UI hint (security/resource_catalog.py:152, served at web_ui/backend/server.py:5122) and is enforced at the DECISION layer: thoughtmachine/security.py:598-613 evaluate_entry_policy returns allowed=False/prompt=False/layer="entry_policy" for policy 'ask' where ask_meaningful is False. A UI may therefore disable the 'ask' option as a hint, but a 422 is never the reason.
[MEASURED] Two workers contradicted each other on this write path and the one that claimed "no entry-map support, everything 422" was wrong. Verify load-bearing backend claims by reading the route yourself (git_read show_file with line ranges) before escalating to the operator.

## 2026-12-22 — [MEASURED] 2026-12-22 (Agent 2, feat/perm-vocab-entry-ui-s7)...

[MEASURED] 2026-12-22 (Agent 2, feat/perm-vocab-entry-ui-s7): vitest in the workspace container fails on temp dirs unless TMPDIR is redirected - /var/tmp is read-only. Working invocation from web_ui/frontend: `mkdir -p /tmp/tmv && export TMPDIR=/tmp && TEMP=/tmp TMP=/tmp npx vitest run <paths> --reporter=dot`.
[MEASURED] 2026-12-22 (Agent 2): the worker's Edit tool escapes non-ASCII, so a diff that touches a line containing an em dash can be mangled silently. Mitigation that worked: forbid non-ASCII in ADDED text, tell the worker never to match an old_string that contains non-ASCII (keep old_string to an ASCII-only suffix/prefix of the line, or splice with chr(0x2014)), and always hand-check the resulting diff for `\uXXXX` literals and mojibake before committing. Verified clean on web_ui/frontend/src/data/apiContracts.js this session.

## 2026-12-23 — Windows first-run failures measured

[MEASURED] Windows launcher defaulted to dev mode (Vite :5173, backend :8000 API-only); the UI reported "Failed to load home directory" because the backend on :8000 was down (`connect ECONNREFUSED 127.0.0.1:8000` from the Vite proxy), not because the home path resolver failed.
[MEASURED] `start_thoughtmachine.bat --prod` failed inside the `for /f "usebackq"` frontend-build-gate call with `Das System kann den angegebenen Pfad nicht finden.` and `Frontend build gate produced no decision - building to be safe`, while a direct `vite build` succeeded (`built in 1.88s`).
[MEASURED] The Python backend then logged `[server] Frontend build error: [WinError 193] %1 ist keine zulaessige Win32-Anwendung` because `subprocess` invoked `npm`/`npm.cmd` directly on Windows; Windows `CreateProcess` cannot execute `.cmd` shims without `cmd.exe /c`.
[MEASURED] `start_thoughtmachine.bat` header displays mojibake (`ThoughtMachine o-coe Starting Web UI`): UTF-8 em-dash and box-drawing bytes decoded under the Windows OEM codepage; the batch file has no `chcp 65001`.
[MEASURED] Firefox to `http://localhost:8000` failed while the server bound `http://127.0.0.1:8000` only; `localhost` can resolve to IPv6 `::1` first on Windows.
[MEASURED] Docker Desktop failed with `Virtualization is disabled in firmware` and WSL with `HCS_E_HYPERV_NOT_INSTALLED` (BIOS/UEFI virtualization off and the `VirtualMachinePlatform` feature not enabled); ThoughtMachine polled Docker every few seconds and printed raw `CreateFile` error `Das System kann die angegebene Datei nicht finden.` Docker is optional for ThoughtMachine and must degrade to one quiet status chip.
[MEASURED] Ctrl+C in the launcher window stopped only the parent process; Vite in its own window/process survived, and ports 5173/8000 had to be killed by hand.
[PLAN] Make production mode (`:8000` serving the built `dist/`) the default on all OSes with `--dev` opt-in. Use one home/path resolver with fallbacks (`THOUGHTMACHINE_HOME`, `USERPROFILE`, `HOME`, Windows KnownFolder, `HOMEDRIVE`+`HOMEPATH`, `%LOCALAPPDATA%\ThoughtMachine`) plus a manual workspace path picker. Invoke npm/npx/vite through `cmd.exe /c <name>.cmd` on Windows (or `shell=True` where safe) and honour `TM_SKIP_FRONTEND_BUILD=1`. Add `chcp 65001` and ASCII-only batch headers. Clean stop for both processes (`kill_thoughtmachine.bat`, kill ports 5173/8000). Add a `doctor` / `/api/setup/status` probe; probe Docker once, treat it optional and stay quiet when absent.

## 2026-12-24 — Worker edit-protocol gotchas

[MEASURED] Worker ApplyEdits gotchas (2026-12-23, Agent 2): (1) passing preview=true to ApplyEdits silently writes NOTHING while reporting success — read the diff back before trusting an edit; (2) a multi-line OLD block that spans a blank line between paragraphs often fails to match — split the edit at bullet/paragraph boundaries instead (the worker's 5-block edit failed until split into 3 sub-edits, each then matched first try); (3) instructing the worker to "mirror the existing test's idiom" beats dictating a helper name — the worker found the real idiom (render(<Component/>), not renderNotice) and flagged my wrong assumption. Also: git_read ls_tree lists TRACKED files only, so gitignored dirs (.thoughtmachine/pr, .thoughtmachine/tmp) always look empty — use show_file on the exact path instead.

## 2026-12-25 — DockerCodeRunner ignores working_dir (worker writes land in the main checkout)

[MEASURED] DockerCodeRunner ignores its `working_dir` argument when a worker runs inside /workspace: pytest and file writes silently land in the main checkout even with working_dir=/workspace/.worktrees/<name>. Symptom: edits appear in `git status` of /workspace instead of the worktree, and tests collect stale /workspace copies. Fix: prefix the command with `cd /workspace/.worktrees/<name> && ...` (and PYTHONPATH=.) and write files by absolute path. Also: git_write restore_path takes `file_path` (not `paths`). This very entry landed that way: it sat uncommitted in the primary checkout for days.

## 2026-12-25 — Surface D setup-doctor panel (branch feat/setup-doctor-panel)

[MEASURED] 2026-12-25 Surface D setup-doctor panel (branch feat/setup-doctor-panel, commit 3b989710, worktree .worktrees/surface-d-doctor): one default2 spawn (purpose coding, 180s, 86s wall, high confidence) wrote 4 files (component 221 lines, selector +2 lines, test 5 cases, PR body) with zero rework. Brief that worked: exact file list, exact contract (render from advisory===true, missing => required, no hard-coded ids, no new endpoint), paths prefixed .worktrees/<wt>/, a flat "no git/bash/tests" rule, and "report a snapshot rather than editing it".

## 2026-12-25 — editing an unregistered red doc turns the citation gate red

[MEASURED] Editing ANY docs/*.md that is not in verify_doc_citations.LEGACY_RED_DOCS and already has failures turns the CI `--gate-changed` step RED even if your own edit adds zero failures (measured 2026-12-25: agent-core-spec 21, host-port 5, DESIGN_RESOURCES 24, NEW_ENGINEER_HANDBOOK 51, operational_unknowns 29 failures vs recorded None). Before touching a doc in a PR, run the gate probe against LEGACY_RED_DOCS; if the doc is unregistered-red, revert that edit and list it under "left unchanged on purpose". MACHINE_INVARIANTS_AND_LORE.md measured 31 == recorded 31 (edit is gate-neutral); ARCHITECTURE_SPINE.md measured 0. Also: `--gate-changed BASE` inside the worker container returns a FALSE GREEN (changed=0) because the container has no git binary — use the direct gate_verdicts probe there.

## 2026-12-25 — operator push commands must name the main checkout

[MEASURED] From inside a worktree, `gh pr create --body-file .thoughtmachine/pr/x.md` fails (the body file lives in the main checkout .thoughtmachine/, and a stale worktree registered against another checkout path fails with "not a git repository"). Always emit `cd ~/PycharmProjects/ThoughtMachine-dev` before push / gh pr create.
