# Gen 80 — Engineering report: pause correctness, worker liveness, one UI-truth gap

Dated 2026-12-07 (UTC 17:00–17:35). Pinned to `dev` = `72e2f6c3`. Author: main agent (orchestrator). Delivery rule in force: this report is the artifact; the chat message carries only its path.

**How to read this.** Every claim names its instrument. Anything not re-executed through the channel that originally failed is marked NOT VERIFIED — that is a to-do, not a caveat.

## 1. Landed and verified live

`fix/pause-deadlock` (PR #596) is merged into `dev` (`43f5951e`, `dev` tip `72e2f6c3`). Its behaviour was verified by a live operator-driven run, not by tests.

## 2. The decisive live receipt (attempt 6)

Operator pressed pause ~44 s into a 600 s foreground container exec (`ContainerExecTool`, container `proto-2`, query `9a93d4a938e244038c73fff6d54c2fe7`).

- Exec receipt: `status: interrupted`, `reason: paused`, `exit_code: 143`, `duration: 45.397390842437744`, `timed_out: false`, `stderr: "Terminated"`.
- Kill block: `killed: true`, `reaped: true`, `method: pidfile+tree`, `pid: 820`, `signalled: [826, 839, 1089, 820]`, `skipped: [838, 1097]`, `survivors: []`.
- Caller envelope: `{status: paused, pause_status: paused, intermediate: true}` returned in 55.2 s — not `WorkerRuntimeLost`.
- Host artifacts (read by the orchestrator, not reported by the worker): `watch.log` 92 lines; payload pid 839 shows `state=S (sleeping)` from 1796662995.234 to 1796663039.479, then `state=GONE` at 1796663041.492; `end.txt` = `END epoch_ms=1796663040.327 last_tick_n=23 payload_pid_file=yes`; `watchdog.pid` = 838.

| Criterion | Evidence | Verdict |
|---|---|---|
| D4b sync path honest | intermediate `paused` envelope with the work attached, 55 s, instead of runtime-lost after ~11 min | PASS |
| D7 output preserved | 26 lines recovered (dir echo, START, TICK n=1..23) + `exit_code: 143` + `reason: paused` | PASS |
| D8 sweep is selection-based | `skipped: [838, 1097]` while the payload 839 is in `signalled`; `survivors: []` is now a meaningful empty list | PASS |
| D8b detachment genuinely survives | `watchdog.pid` = 838 ∈ `skipped`, and `watch.log` keeps sampling n=24→92, i.e. ~138 s beyond the kill, to 1796663178.068 | PASS |
| D6 real kill block, no contradictory note | observed in attempt 4 | PASS |

Three independent clocks agree on the instant of death (`end.txt`, `watch.log`, exec `duration`), so this is a real kill at a real moment, not a timeout in costume (`timed_out: false`).

## 3. Defect board

| Defect | State | Where |
|---|---|---|
| D4b, D6, D7, D8, D8b | fixed + verified live | merged in `dev` |
| D10, D12, D13 | fixed in code, tests only | branch `fix/worker-liveness` = `00cce28e` = PR #597, base was `fix/pause-deadlock`, retarget to `dev` |
| D14 | fixed in code, tests only | branch `fix/worker-pause-notice` = `17ff79ce`, PR not yet created |
| D11 | open | job registry is a module-global dict, never persisted: `Job not found` after a restart, in-flight work orphaned |
| pause policy seam | open | `PAUSE_WHILE_IN_FLIGHT_QUERY = PAUSE_HOLD` hardcoded at `worker_runtime_process.py:121`, no config key |
| D9 | open, UI-side | 'Run' affordance shown while the worker is blocked in dispatch; plus grey-vs-red notice styling |
| D14b | open, new this session | see §5 |

## 4. D14 — the pause notice a worker received was invisible

**Symptom (operator, live).** Pausing the worker produced only a grey `⏸ Worker paused` entry, while the main agent's identical notice rendered in full. An operator auditing a paused worker could not see what the core had instructed it to do.

**Root cause, in layers.** There is exactly one notice builder — `agent/core/agent.py:1549-1586` (`_apply_pause_reading_mode` → `make_system_notice`, text at `:1575-1586`, buffered into `_pending_warnings` at `:1586`). The worker agent is the same `Agent` class, so the worker received the same text (its own reasoning at pause time said "per notice"). But the builder's product is a `role='user'` message in the child's history, and worker forwarding deliberately drops user-role events (`tools/workspace/worker_thread.py:780-783`). The only UI-facing pause record was the `worker_paused` event, whose data dict carried five fields and no body (`worker_thread.py:5535-5541`, same pattern at `:6159-6165` and `:6457-6463`), and the renderer switched on the event name alone and printed a hardcoded constant (`web_ui/frontend/src/components/chat/adaptWorkerEvent.js:427-435`, constant at `:19`).

**Verdict.** A WRITE-SIDE loss (nothing for any renderer to read) with a render-side hardcode stacked on top. Not a styling bug, and nothing to colour.

**Fix (`fix/worker-pause-notice` = `17ff79ce`, 7 files, +338/−9).** One definition — `PAUSE_NOTICE_TEXT` in `agent/core/message.py` — consumed by both the model-facing notice and the `notice` field of all three `worker_paused` payloads; `adaptWorkerEvent` now renders that body. The pill label survives only as the fallback for payloads that genuinely carry no body (older workers), so the UI never claims more than it knows.

**Why I trust it more than "tests pass".**
1. The publish-site guard parses `worker_thread.py` with `ast` and asserts every `_publish_event('worker_paused', {...})` dict carries the constant, with the site count asserted > 0 — a fourth site added later fails the test instead of shipping a body-less event.
2. An anti-restatement test asserts the sentence "You were paused by the user" appears nowhere in `agent.py`, so the text cannot be quietly re-inlined and drift from the UI copy.
3. The transport seam is pinned by a jsdom test that drives the real `WorkerOutputPanel` from the real bridge envelope, and it was validated by mutation: replacing `WorkerOutputPanel.jsx:525` with a copy that drops the payload made the seam test fail while all 120 adapter tests stayed green. That is the proof the test measures the seam rather than itself — and that the hole was real.

Tests run: `pytest` 117 passed across 7 files; `vitest` 133 passed across 3 files.

**Citation check (second instrument).** All 9 SHAs, all 9 cited line ranges and the 7-file/+338/−9 diffstat were re-verified independently against `dev` `72e2f6c3` and the fix branch. The first draft of this report said the pytest run spanned 6 files; it spans 7 (4 + 48 + 65 tests across 1 + 5 + 1 files), and that correction is the only change the check produced.

**NOT VERIFIED:** any live click-through. The original failing case has not been re-executed through the UI, so the receipt is still owed.

## 5. D14b — a single unguarded line carries every worker payload

`web_ui/frontend/src/components/WorkerOutputPanel.jsx:525` is the only code that puts a backend worker-event payload where the adapter can read it. It sits in the generic default branch of the mapping switch (`:389-538`), guarded by `if (!e.request && !e.response)`. If the bridge envelope ever gains a `request` or `response` key, payload fields vanish for every lifecycle event, not only the pause notice. It is now pinned for `worker_paused` only; a table-driven test over the event types would close the class.

## 6. Next work, with prior art that must be reconciled first

D11 is the next real correctness item, not a rendering gap: a restart orphans in-flight work. Before designing it, these branches must be read — `feat/dispatch-job-registry` (`ebbe4ce1`), `feat/pause-policy-seam` (`ba5f7174`), `fix/query-timeout-is-not-runtime-lost`, `fix/envelope-status`, `fix/pause-winddown-delivers`. Designing fresh risks a fifth divergent answer to the same question.

## 7. Asks of the engineer

1. Push `fix/worker-pause-notice` (`17ff79ce`) and create the PR from `.thoughtmachine/tmp/pr-body-worker-pause-notice.md`.
2. Retarget PR #597 to `dev` and merge. Note its evidence is tests only; I want a live re-run of the D12/D13 paths after it lands.
3. Live click-through of D14: pause a worker mid-exec and confirm the notice body appears under the pause entry rather than only the pill. That is the outstanding receipt.
4. Sequencing: `adaptWorkerEvent.js` is shared with Agent 1's UI-truth work. Order us; do not let the merge decide.

## 8. Method rules that paid off

1. Never infer a worker's death from a missing notification — an "analysis killed by a restart" was still running and answered.
2. Two instruments beat one: an independent verifier caught a regression the implementer introduced (a force-spawn refusal bypassed by the new id allocation). Verify tests, never the implementer's report alone.
3. Evidence must land on the host path and be cross-verified; `/tmp` dies with the container, and pre-fix `setsid` did not survive the pause kill.
4. Pre-register pass criteria before a run so victory cannot be declared by feel.
5. A seam test is only honest if breaking the seam makes it fail. Break, observe red, revert, observe green — the cheapest proof a test is not a tautology.

## 9. Tooling friction found this session

1. `GitReadTool` has no `is_ancestor` operation; ancestry must be asked via `merge_base` with `is_ancestor=true`. The error message lists valid operations but not the workaround.
2. `GitWriteTool worktree_add` requires the branch to already exist (fails with a rev-parse error otherwise) and requires `path` to be RELATIVE to the workspace; an absolute path is rejected with "outside workspace /home/jojo/PycharmProjects/ThoughtMachine-dev", naming a path the caller cannot see from inside the container. Three failed calls to learn this.
3. `show_file` rejects `line_end` without `line_start`.
4. `git diff dev...<stale-branch>` is useless for attribution (234 changed paths, almost all of them `dev`'s own progress). Use `merge-base` → branch.
5. Sandbox `TMPDIR=/var/tmp` is read-only, so `vitest` aborts with `ENOENT: mkdir /var/tmp/.../ssr` before collecting tests. Prefix with `TMPDIR=/tmp`.
6. Worktrees get no `node_modules`; symlinking the main tree's `web_ui/frontend/node_modules` into the worktree works for vitest and leaves `git status` clean.
7. The Docker runner sat at its 6/6 ceiling; reusing the existing `proto-2` container avoided it entirely.
8. ~140 `.worktrees` copies break naive repo-wide search; scope to the main tree or exclude `.tmp-wt-*`.
9. A large report body passed inline in a worker brief was lost when that worker's context was auto-summarised mid-task. The body belongs on disk (working doc) with the brief carrying only the path. The worker correctly refused to paraphrase rather than invent a report.

## 10. Nothing in this report is a substitute for these measurements

Live-unverified: D14 end-to-end in a browser; D10/D12/D13 behaviour under a live pause-after-kill cycle; D11 (unbuilt). The freshness method for the backend is to compare the active log's birth time against source mtimes — never trust a restart claim, and never cite `.run/*.log`, whose redirect dies within seconds.
