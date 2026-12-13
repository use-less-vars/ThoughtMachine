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

**M1. `gh pr edit` is unusable on gh 2.45.0.** It is GraphQL-only and its query selects `repository.pullRequest.projectCards`; GitHub retired Projects (classic), so the call exits 1 with a deprecation error *before any mutation*. This affects EVERY PR, not one. Use REST: `gh api -X PATCH repos/OWNER/REPO/pulls/N -f body=@<file>` (lowercase `-f` = raw string; `-F` is typed and may try to JSON-parse). Probe `gh pr edit` before putting it in a handoff — same class of error as `gh pr update-branch` not existing.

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

## 2026-12-12 · READ-COST TABLE — measure a KB file with `mode=summary` before you read it (housekeeping)

Measured 2026-12-12 in this workspace. The numbers drift, the rule does not: run `KnowledgeBaseTool(mode="summary")` FIRST — it prints bytes, lines, total tokens and a per-section token table — then read only the one section you need with `section=`. Full reads are what burn a context window.

| artifact | measured size 2026-12-12 | full-read cost |
|---|---|---|
| `personal/lessons_learned.md` (main-checkout copy) | 68,026 B · 526 lines | ~17.0k tokens |
| `personal/live_tooling_problems.md` | 33,738 B · 241 lines | ~8.4k tokens |
| `personal/task_tracker.md` | larger than any sane read budget | truncates mid-entry; use `section=` |
| `personal/task_tracker_archive_2026-10-29.md` | 522,853 B · 2,059 lines · 298 `##` headings | never |
| `WorkingDocument(action="list")` | the whole registry | truncated mid-list |
| `KnowledgeBaseTool(mode="search")` with a common word | 54k tokens, measured once | use a rare token (a symbol name, `worker_query`), never a domain word |

Two failure modes this prevents: **(a)** spending a whole context window on a read nobody needed — burned at least twice in Gen 70 (a `mode=search` on a common word; a `WorkingDocument(action="list")`); **(b)** treating a TRUNCATED listing as a complete one — the cut is silent, so absence from the output is not absence from the KB. Verify absence with a targeted `section=` read or a rare-token search, never with a truncated dump.

**Which copy was measured:** the KB tool read the workspace's MAIN checkout, not the worktree the worker was editing — 68,026 B / 526 lines there versus 62,061 B / 514 lines in the worktree (the main checkout also carried an uncommitted edit to this file). Both numbers are measured; the cause of the gap is inferred. So: name the copy a size came from, and never compare a size from the KB tool with a `wc` in a worktree as if they were one file.

**Curation cadence (operator-approved 2026-12-12).** Run `KnowledgeBaseTool(mode="archive", older_than_days=30)` monthly. Two preconditions, both measured the hard way: (1) the tool reads the workspace's MAIN checkout, so a run from a worktree curates a file nobody is looking at; (2) that checkout must be clean first — at approval time `/workspace` carried `M .thoughtmachine/knowledge/personal/lessons_learned.md` and untracked `wt/`, so an automated run would have rewritten another agent's uncommitted work. Nothing is eligible yet: the oldest dated entries in `live_tooling_problems.md` are 2026-11-18 (first eligible ~2026-12-18), and in this file 2026-11-25 (~2026-12-25).

**A ticket called "PARTIAL" in a handoff is a claim, not a measurement.** A prior generation's summary left one item open — "K2's remainder: the 11-mode `MODE_CATEGORIES` map" — and a worker was about to be spawned to implement it. It was already complete in `4ecda4a0`: `tools/knowledge_base.py::_MODE_PERMISSION_CATEGORIES` covers all 11 literal modes, `_assert_mode_table_matches_literal()` refuses to import a table that has drifted from the `mode` Literal, and `tests/test_kb_mode_permissions.py` pins coverage in both directions plus unknown/missing mode → `filesystem:write`. Its siblings: K3 = `e8758d54` (the census asks `tools/__init__.py::TOOL_CLASSES` instead of globbing roots), K4 = `1cc8c018` (a doc that git ignores is a doc nobody reads). The triage doc those K-numbers came from, `docs/gen70-dispatch-triage-2026-12-11.md`, is NOT in the repo (absent from HEAD), so this paragraph is the closure's only committed home. Measure HEAD before scheduling work a summary tells you is unfinished.

## Migrated from project/lessons_learned.md (2026-12-12) - content that existed only in the project/ copy
## Gen 60 — The Heat of the Moment

### 1. State versus renderer: the machine is usually fine and something in the middle is lying

Three "the machine is broken" reports in one session, one shape:

- A **stale restart badge** kept claiming a restart was pending after the restarts had happened.
- **"The guards were never committed"** — the working tree was checked out on `dev`, so `git show` rendered pre-fix code and an agent confidently reported that hardening which existed was absent.
- **"0 sessions"** — the registry held 17,300 bytes and 50 entries with valid `workspace_id`s; 46 were marked closed by an unconditional `rebuild_from_disk()` at startup, and every "sessions" surface was counting **open** sessions while calling it a total.

**Rule.** Before believing any report about state, establish **which tree, which layer, and which boolean** the renderer is actually reading. `git read` the exact file on the exact branch first — cheapest check available, and it would have saved all three detours. Corollary: name the subset. A count of open sessions labelled "sessions" is a lie even when the number is right.

### 2. Ask a worker to quote verbatim; never ask it to confirm

A worker asked to "confirm" a claim will confirm it. Workers answer the question that was asked, and confirmation is a question with a preferred answer. A worker asked to "quote the first line of the file, verbatim, including any timestamp prefix" produces something falsifiable in one glance.

**Rule.** Every worker report must contain at least one **verbatim quote** (first line, exact test summary line, exact `git diff --stat` line) plus the command that produced it. Then check the quote against the artifact yourself. Testimony is not evidence (see `vision_ledger.md` V2).

### 3. The tooling itself lies — log it, route around it, do not build on it

Observed live, all in Gen 60/61:

- **`Worker spawn` drops `context["meta"]`.** Metadata sent with a spawn never reaches the worker. Anything the worker must know goes in the `query` text, a `WorkingDocument`, or the task is lost.
- **Long inline `query` payloads are truncated.** A worker was given a multi-page brief inline, received part of it, and **hallucinated the missing part** — the output looked complete and was wrong. Proven workaround: park the payload in a `WorkingDocument`, send a 3–5 line query naming the `doc_id`.
- **`WorkingDocument append` injects a `[YYYY-MM-DD HH:MM:SS] ` prefix** into the section it appends to. Any text copied out of a working document must have that prefix stripped before it reaches a repository file.
- **`git_read show_file` ignores `line_start` / `line_end`** and dumps the whole file — reading "50 lines of `.gitignore`" returned all ~400 of them.
- **`git_read` has no `fetch`.** Remote state cannot be refreshed from the agent surface; a stale `origin/dev` reads exactly like a fresh one.
- **`Worker` spawn status fields are untrustworthy.** One spawn returned `status: "timeout"`, `timeout_triggered: true`, `elapsed_seconds: 421.6` against a `timeout_seconds: 600` request, and the content was complete and correct. Judge the deliverable, not the envelope.

**Rule.** When a tool's report and the artifact disagree, the artifact wins and the tool gets a note. Do not build a workflow that depends on the broken surface — route around it once, and write the workaround down.

### 4. Premise corrections — four things the session "knew" that were false

Each of these was stated with confidence and was wrong. Each one inverted a plan.

- **"The executor was reused."** It was not. Assuming reuse inverted the precedence order of the execution path.
- **"The registry was wiped."** It was not — nothing was lost. The registry was structurally intact and lying about one boolean; the "flat versus wrapped dict" question that followed was a phantom of the wrong premise, and a recovery script written from that premise would have destroyed healthy state.
- **"`vault_repair` deletes directories."** It does not. A documented behaviour that does not exist will be relied on by the next reader.
- **"`.githooks/pre-commit` exists."** It never did. A file that is asserted instead of listed is a hallucination with a plausible path.

**Rule.** A premise is a claim. Verify it with the cheapest artifact that can falsify it — `ls`, `git ls-tree`, `git show <branch>:<path>` — **before** designing anything on top of it. Two of the four above would have been settled by a single directory listing, and the cost of not doing it was a plan built backwards.

### 5. Work that was declared done and was not

Housekeeping files were written into `.thoughtmachine/knowledge/`, declared complete, and were invisible to git: `project/**/*.md` is ignored wholesale and only a named set is re-included by `!` negations. A new file with no negation line does not appear in `git status`, stages as a silent no-op, and dies on the next clone.

**Rule.** Create the `.gitignore` negation in the same commit as the KB file, and verify with `git ls-tree <branch> <path>` — not `git status`, which will happily show an already-tracked-but-ignored file as unchanged. A document that does not survive a clone was never written (see `vision_ledger.md` V5).

---

## Gen 61 — tooling problems hit live, C1/C2 dispatch (2026-11)

Shortcomings of the system observed while dispatching the C1/C2 test-authoring work, recorded as the operator asked. These are properties of the tooling, not of the task.

1. **`Worker spawn` rejects a context-only spawn with `{"error": "worker_name is required for action 'spawn'"}`** even though the tool's own documentation says the name defaults to the default worker. Every spawn needs `worker_name: "default"` spelled out. The error text and the schema description disagree.
2. **`git_write checkout` is unverifiable from its own output.** Previously it returned a plausible success line ("Your branch is up to date with 'origin/...'") while HEAD stayed put, and only a second identical call moved it. This session the first call moved HEAD correctly and printed no output at all. The only reliable check is `git_read rev_parse ref=HEAD abbrev=true` afterwards, every time. Related: `rev_parse` with `abbrev=true` returns the **branch name**, not a short hash (`HEAD` -> `dev`), which reads like a bug until you know.
3. **A merged-and-deleted branch is indistinguishable from data loss on the agent side.** `git_read rev_parse ref=docs/gen60-housekeeping` returned `fatal: ambiguous argument '...': unknown revision or path not in the working tree`, which reads exactly like the branch never existed. The truth was in `git_read log`: PR #311 had merged it (`5eb33d12 Merge pull request #311 ...`). When a ref vanishes, read the log before concluding anything; deletion after merge is normal and the commit is still reachable through the merge commit.
4. **Worker `ApplyEdits` was refused mid-task with reason `token`** ("tool access restricted at the critical context threshold"). The worker called `SummarizeTool` and the same edit then applied cleanly. A context-threshold refusal can look like a permissions failure, and it can arrive in the middle of an edit sequence, so a worker's file may be half-edited when it stops.
5. **`KnowledgeBaseTool` `domain=lessons_learned` resolves to `personal/lessons_learned.md`, not `project/lessons_learned.md`.** The two files genuinely coexist (the tracked generation-scoped one and the large historical one), and the domain name silently picks the personal one. Anything that must survive a clone has to be written to the project file another way.
6. **`npm run test` does not work here:** no summary and exit 124. Run named files instead — `cd web_ui/frontend && TMPDIR=/tmp timeout 150 npx vitest run --maxWorkers=2 <files>`.
7. **`TMPDIR=/tmp` is mandatory.** `/var/tmp` is read-only and the failure surfaces as a misleading `ENOENT` about a file that exists.
8. **A worker's turn is hard-cut at roughly 150–175 s,** and `timeout_seconds` is NOT an upper bound: a 175 s request returned at 154.8 s with `timeout_triggered` set. The cut lands precisely when verification begins, so write every edit first, verify last, and spend a separate cheap turn on verification alone.
9. **A worker that has burned its context is not reusable** — one sat at 84k tokens against an 80k `critical_threshold_tokens` holding nothing but `Respond`/`SummarizeTool`. Re-spawn with `force=True` rather than querying it. Ceilings differ per worker (85k vs 80k); never assume the default.
10. **`git` is absent from the worker sandbox (`host_bash` banned),** so workers cannot inspect history or commit. Git is the orchestrator's job; never put git commands in a worker brief.
11. **`FileSearchTool` over `.` fails on this repo (~42k files).** Always scope a search to a subdirectory.
12. **`FileEditor` under-reports multi-line appends** ("1 line(s)" for a whole section). Verify by re-reading.
13. **`FileSearchTool` can render synthetic bold markers that do not exist in the file,** which breaks a later exact-match edit. Build anchors from a plain read, not from search output.
14. **`git_read cat_file` silently ignores `line_start`/`line_end`** and dumps the file from the top — ~10k tokens on a large source file.
15. **`git_read diff` returns an empty result rather than an error when `file_path` is a list.** Pass one path, or loop per file.
16. **`git_read merge_base` takes its operands as `a` and `b`, not `commit1`/`commit2`,** and reports a non-ancestor as a sentence rather than a failure — read the text, not the exit status.
17. **A worker's context can be summarised mid-turn, destroying a long verbatim payload it was told to transcribe.** Keep payloads short, or split them across turns.

No stop/pause procedure failed. The standing V1 workaround (park the brief in a `WorkingDocument`, send a 3-5 line query naming the `doc_id`) worked again.

---

## Gen 61 — the control plane

### 1. The Stale Prompt Trap

A resumed agent obeyed a `[System Notice: You are paused]` that was three turns old and refused a fresh query, because the notice was still sitting in its history and nothing ever contradicted it. The agent was not confused about what it could do; it had been told, once, and the telling never expired.

**Rule.** Every unpause must inject a counter-notice as explicit as the pause notice was, and both must be written by symmetric code paths. The delivery path matters as much as the text: the pause notice is buffered in `_pending_warnings` and every flush site for that buffer runs *after* the LLM call, so a resume notice put in the same buffer would miss the first post-resume call — exactly the turn the stale notice poisons. Use `Agent.leave_reading_mode()`, the only `clear_restriction()` caller outside `state.py`, and write straight to history.

**Corollary.** An instruction the agent can read is an instruction the agent will keep obeying. Anything injected into history needs a stated lifetime, and something must revoke it.

### 2. The Split-Brain UI

The backend sent a tool call and its result as two independent events with no shared id, and the UI dutifully rendered both — one call, two bubbles, one of them a result with no visible cause. Neither half was wrong; the pairing simply did not exist anywhere in the system.

**Rule.** Every IPC/WebSocket event needs a unique id, so the consumer can upsert idempotently instead of appending blindly. For history written before the id existed, derive a synthetic one from position (`legacy:{msg}:{tc}:{name}`, `legacy:result:{msg}`) — position keeps genuinely repeated identical calls distinct, and a reserved prefix cannot collide with a real id. Never pair a result that has no id: an unpaired row is honest, a wrongly paired row is a lie.

**Corollary.** "The frontend should have known" is not a diagnosis. If the wire format cannot express the relationship, the fix belongs on the wire.

## 2026-11-16 — C76 marker sweep (Gen 69): seven rules, earned over four chunks

### 1. Three units of measure — never interchange them
A trust-harness marker sweep produces three *different* numbers, and every wrong claim this sprint came from treating one as another:
- **AST B sites** — syntactic occurrences of the trust gate in source. A property of the *code*, not of the markers. Marking tests does NOT move this number.
- **Decorator lines** — how many marker decorators were physically added.
- **Marked node ids** — how many *collected test ids* those decorators actually cover.
Measured on the 26-file `tests/` set (integration excluded): 111 sites, 177 decorator lines (45+53+59+20), 195 marked node ids (58+56+59+22). The decorator→node ratio is NOT a constant: 1.29x, 1.06x, 1.00x, 1.10x across four chunks. It can also be below 1.0 in the other direction, when one decorator lands on a `@parametrize` (one decorator / three ids). Never extrapolate a fan-out ratio from chunk N to chunk N+1; measure every chunk.

### 2. The flag-off measurement recipe: <=8 files per batch, redirect, never pipe
- Batch at most ~8 files per pytest invocation (integration tests are far slower: batch ~3-4).
- ALWAYS redirect output to a file under `logs/` in the worktree and read the file afterwards. NEVER pipe pytest into `tail`/`grep`/`head`: the container is hard-capped at 512 MB, piping makes the process die with rc 143/137 and you lose the summary line, which is the only part you needed.
- Containers are ephemeral per tool call, so `/tmp` does not survive between calls. Logs go under the worktree, not `/tmp`.

### 3. Mutate by symbol anchor, verify the sha, restore byte-identically
- Mutate the trust fixture by searching for its **symbol** (a def/name), never by line number or by a remembered short name. Line numbers drift; briefs lie.
- Record `sha256sum` of the file before mutating, after mutating, and after restoring. The restore must be byte-identical, not merely 'looks right'.
- Verify restoration with `git diff <file>` from inside the worktree; an empty diff is the only acceptable proof.
- Practical trap when asserting on fixture source: a `count()` over a Python *list* of lines never matches an indented string — count on `'\n'.join(lines)` instead. And substring-matching a line you want to KEEP is unsafe when it is a substring of a line you want to REMOVE (e.g. `enable_test_harness_trust(True)` inside `auth_boundary.enable_test_harness_trust(True)`); match on the exact stripped line.

### 4. Probe-first: make it fail, read the ids, then mark exactly those
The sequence that worked four times: mutate the trust gate OFF -> run the target file(s) flag-off -> read the actual failing node ids from the report -> apply markers to exactly those tests -> re-run flag-off and require zero failures -> restore and re-run flag-on and require zero failures. Marking before probing guesses at coverage and silently over-marks. A whole-file mark where only some tests are flag-dependent produces *inert* markers: they pass in both directions and therefore prove nothing (chunk 2 left 5 such ids in one file; they are queued for the dead-test burn-down, not celebrated as coverage).

### 5. The closure proof is a summation, not a percentage
The gate that actually convinces: flag-ON `257 passed, 0 failed`; flag-OFF `0 failed, 257 passed`. Both directions equal the *collected* total (257), so no test is left unaccounted for in either direction. State all three numbers (collected, on, off). A pass count alone can be satisfied by tests that skip or vanish.

### 6. Short names in a brief are a hazard, not shorthand
A brief that names files by fragment (`sidecar_clobber_guard`, `grain_projection`, `vocabulary_closure`) will resolve to the wrong file roughly half the time — in one chunk, 7 of 11 short names pointed at the wrong path. Two specific traps:
- `tests/web_ui/backend/...` and `web_ui/backend/tests/...` are transposed twins; both exist, only one is collected.
- `sidecar_clobber_guard` is `test_permission_sidecar_clobber_guard.py`, NOT `test_sidecar_clobber_guard.py`.
Resolve every path before writing anything, and echo the resolved absolute-ish paths back in the report so the reviewer can check them without re-deriving them.

### 7. Tooling gaps observed live (for the engineers)
- `git_write commit` can fail with exit 1 and an EMPTY body when nothing is staged. Always run `git status` after a commit; never trust the return alone.
- `git_read diff` on a CLEAN file returns 'no diff output ... check the path spelling'. It reads like an error but means success; there is no way to distinguish 'no change' from 'no such path'.
- `git_read show_file` requires the parameter named `path`; passing `file_path` errors 'path is required'.
- `git_read show` maps `format` to `--format=`, so `--stat` is rejected (exit 128).
- `git_read ls_tree` does **not** ignore `path=` — it forwards it to git as a pathspec after `--` (`tools/git_info_tool.py:2243-2245`), so the listing is filtered and full paths are kept. `prefix=` is not an `ls_tree` argument at all (it belongs to `for_each_ref`, `:578-582`), so the older version of this bullet was misattributing a parameter rather than observing a dropped filter. The genuine trap is `path="<dir>"` **without** `recursive=true`: that returns the single tree entry for the directory — one line — which reads exactly like an ignored filter. Re-rooting is done by `treeish="<rev>:<path>"`, not by `path=`.
- `Worker` results intermittently come back with `status: null` / `confidence: null`. That is NOT a completion signal; verify the artefact on disk.
- The worker container is hard-capped at 512 MB regardless of a larger `mem_limit` in config.
- The worker container has no `git`, so a worker's claim to have run git commands is false by construction.
- Positive note: asking for a 900 s worker timeout is refused and clamped to 600 s, with a clear explanation. That is exemplary behaviour and worth keeping.

## 2026-11-19 — three rules from a documentation ledger (Gen 70)

### 1. The branch is a shared reference; the worktree is the isolation

Every checkout of this repo points `dev` at the same `refs/heads/dev`. Two agents on two branches, one shared checkout, and whichever one runs `git checkout` last decides what the other one is looking at. `724dcc89` fixed the acute form by making the default `worktree add --detach`; C100 records the hole that remains — when the resolver cannot create a worktree it falls back to the shared checkout instead of refusing (`tools/workspace/worktree_defaults.py:170-191`). A fallback that succeeds quietly is worse than a failure that stops you, because the failure is the only signal you were about to share state.

### 2. The key names an owner and the lookup ignores it

A key can exist, be documented, be present in the file — and still be read by nothing on the path that acts on it. Anything that answers "who owns this?" by reading the key is answering a different question than the code answers, and the two answers stay compatible for months because neither is checked against the other. Before trusting an ownership or permission field, find the line that reads it. If you cannot, the field is a comment.

### 3. A measurement whose root is unstated is a rumour

"~40 hardcoded dev/master literals" became **5 occurrences on 4 lines** the moment somebody named the directories being counted (agent 0, scripts 3, tools 2, web_ui/backend 0). "10 required checks", "11 unique contexts", "18 in-tree" are not three estimates of one number — they are three tallies of three different objects, and a sentence that mixes them is wrong whichever digit it picks. A count without its root is not a low-confidence count; it is not a count.

### 4. An instrument is what makes a number a measurement

Two figures moved through this ledger in the same week and only one of them survived contact with a command. "~40 hardcoded branch literals" collapsed to 5 the moment somebody named the directories being counted; "18 required checks" collapsed to 11 unique contexts the moment the ruleset was queried directly, and the seven-name gap turned out to be jobs that are *declared* in workflows and *not* enforced by the ruleset. Nobody was lying in either case — a figure only its author can reproduce is an attribution wearing a measurement's clothes, and the remedy is not a confidence interval, it is the command.

Four habits follow, and all four are cheap:
- Write the command, not just its output. `gh api repos/:owner/:repo/rulesets/<id> --jq '.rules[] | select(.type=="required_status_checks") | .parameters.required_status_checks[].context'` survives review; "the operator measured 11" does not, because the next reader cannot tell which question produced it.
- "Unverified" is a status, not a verdict, and it is not the same as "verified wrong". The `ls_tree` re-root claim and the auth-e2e exclusion were both parked as UNVERIFIED in the same audit; one turned out false and the other true. Parking both was correct, and the failure mode to avoid is closing either on the strength of the word alone.
- When the instrument yields an approximate number, say so in the same sentence that quotes it. The branch count here is "150+" from an operator count with no command recorded — usable as an order of magnitude, unusable as a fact, and the entry has to carry that distinction or the next reader will launder it into a precise number.
- A paste retires the paragraph that reconstructed it — record the retirement. When an instrument's output arrives verbatim, the paragraph that inferred the same thing loses its reason to exist; removing it is itself a finding. Here the reconstruction landed on the same eleven names, which is a fact about that week, not a property of the method. Say so where the paragraph was, rather than tidying it away.

## 2026-12-05 · Gen 76/77 · The worker-memory defect: three layers, three fixes, four corrections to our own record

A worker killed mid-turn used to be unrecoverable in a way that *looked* like recovery. Measured, not reasoned: `dev` = `1d6c50c3`; shipped as #572, #574, #576, #577, #578, #579.

**The defect has three layers, and only the first two are fixed.**
1. **The record cannot carry work.** `InflightRecord` = `{query_id, query, attempts, last_tool{name,args_hash}, reason, generation}`. There is no tool output, and `_save_context()` is deliberately not called mid-turn (`worker_thread.py:868-877`). Recovery replays a QUESTION. This layer is **not** fixed: it is a cost/latency decision, not a bug.
2. **The wedge.** A stale `inflight` row whose generation EQUALS the successor's is declined by adoption, the generation gate reads equality as "mine", and the fence then refuses WP1/WP2/WP3 for the life of the slot — the turn runs unjournalled, silently (invisible before #572, audible after). Fixed by deriving the generation from THREE ledgers (`max(epoch, sidecar+1, record+1)`, #576): both directions of drift are real in the wild — one slot's sidecar lagged its record (7 vs 8), another's led it (434 vs 432). Never trust one ledger.
3. **The orphan.** A `recoverable` record left by a dead incarnation has NO consumer anywhere: `clear_inflight(` has one production caller, `read_inflight(` one, `adopt_inflight(` one (which declines that status by design), and `STATUS_RECOVERABLE` is written once and never read as a decision input. The row therefore blocks every later write forever. #578 adds `reclaim_inflight`: it **archives** the row (`inflight.reclaimed.<author>.<stamp>.json`, same directory) instead of deleting it, refuses in seven named cases, and trusts only the generation axis as proof of death — `worker_is_live` and heartbeat age both FAIL OPEN and cannot answer for a thread-mode predecessor, and a predicate that fails open must never gate an archive. NOTE: #578 ships the control, not a caller; spawn deliberately still leaves a park byte-identical (`tests/test_worker_adoption_at_spawn.py`), because a park is the operator's to resume.

**Four corrections to our own record — each caught by measurement, none by confidence.**
- "clear_inflight has no generation gate" — FALSE, C120 shipped it (`inflight_journal.py:924`, gate `:986`, pinned at `tests/test_inflight_journal.py:333-404`). The false claim reached a published PR body before it was checked.
- "There is no resume-side consumer" — half false: adoption DOES enqueue the recovered query (`worker_thread.py` ~:5083-5112). It replays the query, never the work — which is the real defect, and a weaker claim than the one made.
- "The wedge is confirmed in the wild" — overreach: adoption is lazy (turn start), and that slot never took a turn after the kill. What the wild proves is narrower: a complete record with no output survives a restart untouched.
- A "RED receipt" that was not one: the first run failed on a broken harness (`AttributeError: WorkerThread.worker_dir`), not on the defect. Rejected, the original blob was restored by hash, a real RED forced (`3 failed, 1 passed`), and only then was the green accepted.

**Rules worth keeping, each paid for.**
- A refusal that cannot name its layer is a rumour with a stack trace. Name the control, the object and the path — and if a published test pins the exception TYPE, honour it by SUBCLASSING (`GenerationStampError(OSError)`) instead of leaving the path unnamed.
- The message must describe the layer it names: a shared template written from one layer's point of view produced "cannot stamp the generation sidecar … (layer: generation allocation)" — the right label in the wrong sentence.
- A design that exists only in a dispatch message is lost the moment a worker summarises; two slices died that way. Write the design to a working doc and hand over the PATH.
- Deleting a record destroys evidence; archiving it is recoverable. When a control cannot prove it is safe, it must REFUSE, not degrade into a different control.

## 2026-12-05 · Gen 76 · What a restart DOES keep, and the three mitigations that were actually measured

Salvaged from a parked stash that was otherwise superseded. The claims below survived re-measurement; the ones that did not are listed at the end.

**A conversation survives a graceful restart; an in-flight TURN does not.** Two independent probes. (a) A token seeded into a worker slot with an explicit no-disk instruction was quoted back after the backend restarted, and the worker then corrected a false premise planted in the question — it retained the conversation, not just a fact. Corroboration that the process really restarted: the per-thread budget moved from 300 to 600, a value set at spawn by the new process. (b) The kill case is different: with a 4-minute sweep running, two completed tool results and a third in flight, a Ctrl+C plus restart left the worker unable to report ANY of the three — not the task, not the integer it had printed, not the marker it had invented. The transcript rolls back to the last COMPLETED turn.

So: do not build a `last_context.json` flush. Persistence already works for conversations; the real gap is that tool calls and results inside a killed turn are lost, and the honest fix is to journal each completed tool call+result as it lands and either resume the partial turn or surface it ("an interrupted turn ran X, Y, last output Z") instead of silently rolling back.

**Why "amnesia" is usually a wall, not a loss.** When context crosses the critical threshold, the toolset is stripped to Respond/SummarizeTool. A worker that can no longer read a file says "I cannot see anything", which reads exactly like memory loss and is not. The recoverable move, measured: put `SummarizeTool` as an explicit CALL 1 in the query, ordered and non-negotiable. 90,275 tokens -> 68,950, all tools restored, 48 tool calls, 125 s. Forbidding summarisation "to protect evidence" cost four dead dispatches.

**A summarised worker still knows the code and GUESSES line numbers.** It offered 3904/3912 and ~5070 for a region whose real bounds are 4902-4962. Every anchor coming back from a summarised worker must be re-verified before it reaches a commit, a PR body or a KB entry.

**Names that do not do what they look like.** `worker_name: "default2"` in a context dict does NOT spawn a second worker — the envelope comes back `worker_name: "default"`, `instance_id: 1`, and the registry label for a second instance is `default#2`. Ask for instance 2 explicitly or do not count on a second slot.

**Superseded in the same stash, kept here as a warning:** that clear_inflight had no generation gate (false, C120 shipped it); that there was no resume-side consumer (half false — the query is replayed, the work is not); and a recommendation to build a `last_context.json` feature (killed by the restart measurement above).

## Correction (2026-12-12) - the two-file lessons split is closed

`personal/lessons_learned.md` is the single canonical lessons file, tracked in git, so it does survive a clone. The former `project/lessons_learned.md` was folded into it verbatim and deleted. The claim above that the two copies were distinct, and that a clone carried only the `project/` one, is superseded.
