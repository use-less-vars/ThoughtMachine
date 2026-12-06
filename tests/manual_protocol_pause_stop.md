# Manual protocol — Pause and Stop

**Kind:** measurement device, for one operator and one engineer to run together. Not a checklist of intentions.
**Target tree:** `dev` @ `2e7549b24a16f511e028efc93f46f68a814871eb` (`2e7549b2`). Re-measured on that commit on 2026-12-06; every `file:line` anchor below was checked there. Where an anchor moved, the number that was true on the previous tree is kept beside it, marked **SUPERSEDED** — the old text is the only record of which tree a defect was measured on. If an anchor's *text* no longer matches the sentence, the sentence is stale, not the code (§0).
**Superseded target (kept as history):** `dev` @ `1d6c50c3` — the tree this document was originally written against.
**Run:** date ______  operator ______  engineer ______  commit ______

---

## 0. Re-measured on `2e7549b2` (2026-12-06)

The previous revision anchored every claim to a line number on `1d6c50c3`. On `2e7549b2` fourteen line numbers had moved, three cited lines no longer contain the claim, and three of the claims themselves had stopped being true. A protocol that fails because the *documentation* rotted does not detect a wrong tree — it teaches the operator to skip the check.

**The rule this document now runs on:**

> **LINE NUMBERS DRIFT, VALUES DO NOT.** An anchor is satisfied when its TEXT exists in the named file and carries the expected VALUE. The line number is a hint: true on the date it was written, informational on any other tree.

**Re-measurement scorecard** (`2e7549b2` vs. this document as first written on `1d6c50c3`):

| Outcome | Count | Meaning |
|---|---|---|
| anchor matched | 15 | cited text present at the cited line; nothing changed |
| anchor shifted | 14 | cited text present, at a different line; corrected below, old number kept as SUPERSEDED |
| anchor gone at the cited line | 3 | nothing matching the claim at the cited line; line re-measured and corrected |
| claim substantively stale | 3 | the sentence, not just the number, was no longer true |

The three substantively stale claims, so a reader can find them without diffing the document:

1. **Step 5 / DEFECT B** — "`docker build` has no pause or cancel poll" is no longer true: the poll exists end to end. What is now true is a different hazard: the read stops and the daemon keeps building.
2. **Step 8 / DEFECT C** — "the paused envelope deliberately carries no partial output" is no longer true: the envelope now carries a `partial` evidence block.
3. **Step 3 / PASS** — "`elapsed` < 1.0 s (one 0.5 s poll slice plus scheduling)" mis-describes `elapsed`: it is measured from `_wait_started`, stamped when the interruptible wait begins *after* the command was launched (`infra/container_manager.py:2724`), so it grows with how long you waited before pressing, not with the poll granularity.

**Tree facts that decide verdicts below, all verified on `2e7549b2`:**

- `infra/container_exec_kill.py` **does not exist** anywhere on this tree (`find -name 'container_exec_kill*'` and `grep -rn --include=*.py` both return nothing). There is no in-container kill path to exercise — see Step 4 and Step 4b.
- The only process kill on the container-exec path is the hard-timeout branch, `infra/container_manager.py:2755-2761`.
- A pause during a container exec returns an envelope without killing anything, and says so in code: `infra/container_manager.py:2674-2681` and `:2745-2751`.

---

## 1. Purpose and rules of evidence

We accept no claim that was not observed. Each step below records four things — the timestamp of the press, the on-screen result verbatim, the envelope JSON verbatim, and the disk evidence (file path plus the line that was read) — because the failures this protocol hunts are exactly the ones that leave no trace in the UI. A skip is not a pass. Every `PASS` rule below states what must become true *after the fixes in flight*; every step also states **today's known behaviour**, measured on this commit. Where today's behaviour fails the PASS rule, that FAIL is the measurement being taken, and must be recorded as "measured defect A/B/C", never as a new regression.

- **R1** One clock. Timestamps in UTC, ISO-8601, milliseconds (`date -u +%FT%T.%3NZ`), taken from the host, not from memory.
- **R2** Screen evidence is quoted, not summarised: banner text, button state, whether streaming stopped mid-token.
- **R3** Envelopes are pasted whole. A paraphrased envelope is not evidence.
- **R4** Disk evidence names the file and the line read.
- **R5** A step that cannot be run is recorded `SKIP` with the reason. A skip is not a pass.
- **R6** A FAIL that repeats a step's "today's known behaviour" is a confirmed defect, not a regression.
- **R7** Every claim in this document carries the anchor that can falsify it.

---

## 2. Preconditions and setup

Target state: one fresh session `$_SESSION`, the main agent, exactly one spawned worker `w1`, and one container `$CTR` started by `w1`.

**S1 — capture the server log.** Launch the backend yourself with output redirected to a file; call it `$SERVER_LOG`. The Pause path's server side is `web_ui/backend/server.py:2295-2312`, so every press must produce a line in that log. If you cannot name `$SERVER_LOG`, Steps 1 and 3 are `SKIP`.

**S2 — note identifiers.** Session id `$_SESSION`, workspace id `$_WORKSPACE_ID`, and the worker slot label (`default` for the first instance).

**S3 — worker disk slot.** `<workspace_dir>/workers/<session_id>/<instance_label>/status.json`, built in one place (`tools/workspace/worker_registry.py:239-253`) and written by `tools/workspace/worker_thread.py:7154` (`def _write_status_file`; **SUPERSEDED:** `:7092` on `1d6c50c3`). Record its path and its `mtime` before each step.

**S4 — container identity.** `docker ps -a --filter label=thoughtmachine.workspace_id=$_WORKSPACE_ID --format '{{.ID}}\t{{.Names}}\t{{.Status}}'`; per-worker containers additionally carry `thoughtmachine.worker` (`infra/container_manager.py:2367` — the workspace label; `:2390` — the worker label; both verified unchanged on `2e7549b2`). Record `$CTR`.
**Pin it by the worker label, not by the workspace label.** Every container in the workspace carries `thoughtmachine.workspace_id`, including the main agent's and any persistent/resource container, so "the first match" is not necessarily `w1`'s: `docker ps -a --filter label=thoughtmachine.worker=$_SESSION:w1 --format '{{.ID}}\t{{.Names}}\t{{.Status}}'` (value shape `"<session_id or 'unknown'>:<worker_name>"`, `:2381`), then confirm the id equals the `container_id` the Step 3 envelope named. A Step 4 measurement taken on the wrong container is not a measurement (§6 R1).

**S5 — the long command.** Through the container exec tool run `sleep 900 & echo $!`, so the in-container PID is visible in the tool result. That PID is the subject of Step 4.

**S6 — where the envelope surfaces.** Tool results render into the session transcript. The interrupted-exec payload shape is `infra/container_manager.py:2708-2722` (`status`, `interrupted`, `reason`, `exec`, `container_id`, `command`, `elapsed`, `exit_code`, `stdout`, `stderr`, `note`); the paused worker-query envelope is `tools/workspace/worker_thread.py:10463-10485` (**SUPERSEDED:** `:10376-10410` on `1d6c50c3`). Its key set on this tree is `error`, `note`, `worker_name`, `job_id`, `instance_id`, `instance_label`, `status:"paused"` and — new here — `partial` (§Step 8).

**S7 — prove the tree before you start.** Four anchors. For each one assert that the **TEXT exists** and that its **VALUE is the expected value**; record the observed line number as information only.

```
# text present? value as expected?   (the line number is informational)
grep -n "_WAIT_SLICE_SECONDS = " infra/container_manager.py      # expect value 0.5    (observed here: 2682)
grep -n "for chunk in build_logs" infra/containers/executor.py    # expect the text      (observed here: 266; this doc used to say 210)
grep -n "PAUSE_WINDOW = " tests/test_pause_in_flight_policy.py    # expect value 5.0    (observed here: 73)
grep -n "SLEEP_BUDGET = " tests/test_pause_reaches_sleep_tool.py  # expect value 10.0   (observed here: 47)
```

- **The gate passes** only when all four anchors exist **and** every value is the expected one. Record the four observed line numbers in §4. A line number that differs from the hint printed above is **not** a failure.
- **REFUSE HARD — stop, do not start the run —** if any anchor text is **GONE** (no match at all in the named file) or any **VALUE differs** (`_WAIT_SLICE_SECONDS` not `0.5`; `PAUSE_WINDOW` not `5.0`; `SLEEP_BUDGET` not `10.0`; or no `for chunk in build_logs` loop in `infra/containers/executor.py`, which means the build-read code this protocol measures is not the code you are standing on). A refused gate is recorded as `SKIP — wrong tree`, and no step below may be run.

**Why the gate is written this way.** Its job is to stop a run on the wrong tree, and only that. The previous revision required all four *line numbers* to match, and one of them had drifted (`for chunk in build_logs`, cited at 210, actually 266) — so the gate fired on documentation rot on every run. **A gate that fires on doc rot trains the operator to skip the gate, and the wrong-tree run that follows is written down as evidence.** Values and text survive refactors; line numbers do not.

---

## 3. The steps

Each step: **ACTION / OBSERVE / DISK EVIDENCE / PASS / FAIL / today's known behaviour**.

### Step 1 — Pause the main agent mid-generation

- **ACTION:** give the main agent a prompt that streams for more than 60 s; press Pause about 10 s into streaming. Record `t0` = press.
- **OBSERVE:** button state; banner text; whether streaming stops mid-token; whether any dialog appears.
- **DISK EVIDENCE:** `$SERVER_LOG` lines around `t0` (the `pause_session` branch); the `status.json` of the main worker (`mtime` + content); the frame's `pause` object, which the server sends on the same frame (`web_ui/backend/server.py:2306-2312`; **SUPERSEDED:** `:2312-2313` on `1d6c50c3`).
- **PASS:** first visible UI change within 2 s of `t0` (measured, not estimated); generation stops; exactly one banner; the frame's `pause` outcome reports `status="acknowledged"` with `delivered=true` when a live worker was signalled (`tests/test_pause_is_honest.py:110-133`).
- **FAIL:** more than 2 s with no visible change *and* no server-log line timestamped at the press; zero banners; or an outcome of `refused` / `no-live-instance` while a live worker existed.
- **Today:** Pause is a WS frame, not HTTP. `web_ui/backend/server.py:2295-2312` calls `bridge.pause()` inline on the asyncio loop, then `await ws.send_json(...)`. The frontend is fire-and-forget: `web_ui/frontend/src/components/QueryBar.jsx:389` sends `sendCommand('pause_session', {})` (**SUPERSEDED:** `:369` on `1d6c50c3`; `:369` on this tree is `sendCommand(...imagesEnvelope...)`), and `web_ui/frontend/src/components/SessionTab.jsx:364-380` only guards the transport (stale session, socket not OPEN) — nothing awaits a worker. So a UI stall is **not** explained by the pause path; if you observe one, capture the three timestamps (press, server-log line, banner) and file it as *mechanism unidentified*. The worker side is non-blocking: `tools/workspace/worker_thread.py:3652` (`def pause`) sets `_pause_event` (`:3702`), clears `_resume_event` (`:3703`), writes the pause command, enters reading mode and queues the park sentinel (**SUPERSEDED:** `:3590-3712` on `1d6c50c3`).

### Step 2 — Resume and make it restate its work

- **ACTION:** press Resume; then ask: "state the last completed tool call and the next step you intended."
- **OBSERVE:** does it continue or restart; can it name the interrupted tool.
- **DISK EVIDENCE:** transcript before/after; `status.json` transition (paused → busy) with both `mtime`s.
- **PASS:** resumed within 2 s; the restatement matches the pre-pause transcript; the paused turn **continues** rather than silently restarting from scratch.
- **FAIL:** restarts the turn; cannot name the interrupted tool; resume accepted but the worker stays paused.
- **Today:** pause is "stop working, not stop existing" — the worker body is parked with containers and status intact (`tools/workspace/worker_thread.py:10465-10471` note; **SUPERSEDED:** `:10376-10410` on `1d6c50c3`). Memory of an interrupted turn is explicitly outside what this step can prove (§5).

### Step 3 — Pause a worker during a container exec

- **ACTION:** have `w1` run `sleep 900` through the container exec tool; wait until it is visibly running; press Pause at `t0`; `t1` = when the tool result appears.
- **OBSERVE:** the tool-result envelope; `w1`'s status; whether the UI claims the turn finished.
- **DISK EVIDENCE:** envelope JSON verbatim; `status.json`; `$SERVER_LOG` around `t0`.
- **PASS:** envelope `status="interrupted"`, `reason="paused"`, `interrupted=true`, non-null `container_id`, and the result arriving within one poll slice *of the press* — `t1 - t0` ≲ 1.0 s, with `_WAIT_SLICE_SECONDS = 0.5` (`infra/container_manager.py:2682`) as the polling granularity that bounds the detection delay. The pinned regression bound in `tests/test_container_exec_interrupt.py:156` (pause variant `:190`) is `< 5.0`. **Do not read the envelope's `elapsed` as `t1 - t0`:** `elapsed = round(time.monotonic() - _wait_started, 3)` (`infra/container_manager.py:2717`) with `_wait_started` stamped at `:2724` when the interruptible wait begins *after* the command was launched, so a pause pressed 10 s in reads back `elapsed ≈ 10`. **SUPERSEDED CLAIM:** this step previously required `elapsed` < 1.0 s "one 0.5 s poll slice plus scheduling" as the evidence of a prompt return; that is not what the field measures. Time the press and the result yourself (§6 R3). Bounded-pause precedents already exist: `tests/test_pause_in_flight_policy.py` (`PAUSE_WINDOW = 5.0`, `:73`) and `tests/test_pause_reaches_sleep_tool.py` (`SLEEP_BUDGET = 10.0`, `:47`).
- **FAIL:** the wait runs to the full timeout; the envelope claims completion with an `exit_code`; `reason` is `turn_cancelled` when only Pause was pressed.
- **Today:** the chunked wait polls every 0.5 s (`_WAIT_SLICE_SECONDS = 0.5`, `infra/container_manager.py:2682`) and returns on `_pause_requested()` with reason `"paused"` (`:2738`; payload `:2745-2751`; **SUPERSEDED:** `:2742-2749` on `1d6c50c3`). Note the transport split you must record: thread mode returns `status="interrupted"` (`tools/workspace/worker_thread.py:3194` `_interrupted_reply`, status at `:3204`; **SUPERSEDED:** `:3130-3152`), process mode returns `status="paused"` (`tools/workspace/worker_thread.py:10463-10485`, status at `:10478`; **SUPERSEDED:** `:10376`).

### Step 4 — KILL SWITCH: is the process still alive inside the container after the tool returned?

*This is the most important line in this document.*

**EXPECTED VERDICT ON `2e7549b2`: FAIL.** This is the designed outcome, not a mistake. The pause path on this tree stops *waiting* and nothing else: `infra/container_manager.py:2674-2681` states in code that the in-container process was never launched as a killable handle, so the interrupt "does NOT kill the container, does NOT drop it and does NOT claim the command was cancelled … future work"; the pause branch repeats it at `:2745-2751`; the only `container.kill()` on this path is the hard-timeout branch at `:2755-2761`; and `infra/container_exec_kill.py` **does not exist on this tree**. So `sleep 900` must still be running at `t2` and at `t2 + 60 s`.

**A PASS at Step 4 on this sha is a MEASUREMENT ERROR and must be investigated as one**, not recorded as a success. There is nothing on this tree that could end the process, so a pass means you measured the wrong thing — see the two record-keeping requirements below and §6 R1.

- **ACTION:** at `t2`, immediately after Step 3's tool result: `docker exec $CTR ps -o pid,etime,args -e | grep 'sleep 900'`. Repeat at `t2 + 60 s`. Also `docker top $CTR`.
- **OBSERVE:** whether a `sleep 900` process exists, and its `etime`.
- **DISK EVIDENCE:** both `ps` outputs pasted with their timestamps; `docker top` output.
- **Record-keeping requirements (mandatory):**
  - **Right container.** Pin `$CTR` by the `thoughtmachine.worker` label (`infra/container_manager.py:2390`; value `<session_id>:<worker_name>`, `:2381`) and check that it equals the `container_id` named in the Step 3 envelope. Do **not** take the first container matching `thoughtmachine.workspace_id` (`:2367`) — every container in the workspace matches that, including the main agent's.
  - **The pid must be SEEN before its absence counts.** S5's `echo $!` must have printed an in-container pid that you saw inside the tool result at `t2`, and `ps` must have shown that pid alive at least once before any later absence is offered as evidence of a kill. Record the pid value. **An absence in a container that never ran the command is indistinguishable from a PASS**, and a broken pipe (`docker exec` against a stopped container, an empty result from a filter typo) reads as absence too.
- **PASS (post-fix):** no live `sleep 900` at `t2` and none at `t2 + 60 s` — a pause that interrupts a process must end that process. (Not achievable on `2e7549b2`; that is what Step 4b is for.)
- **FAIL (today, expected):** the process is alive at `t2` and still alive at `t2 + 60 s`. This is DEFECT A, the kill switch.
- **Today — DEFECT A:** an interrupted exec abandons only the **wait**. `infra/container_manager.py:2731-2736` (cancel) and `:2745-2751` (pause) return the payload with a note saying the process "was NOT killed and may still be running" (**SUPERSEDED:** `:2730-2749` on `1d6c50c3`), and `tests/test_container_exec_interrupt.py:133` pins the wait returning promptly *without killing* (`:156`; paused variant `:161-190`). The only kill is the hard-timeout path (`infra/container_manager.py:2755-2761` → `container.kill()` + `_drop_container`; **SUPERSEDED:** `:2762-2769`), and `_drop_container` itself only removes registry entries (`:5189-5192`; **SUPERSEDED:** `:5119-5122`). So: the tool returns, the process keeps running, unobserved. A FAIL here is the measurement, not a mistake.

### Step 4b — (POST-MERGE) prove the in-container process is DEAD — **NOT RUNNABLE on `2e7549b2`**

**NOT RUNNABLE on `2e7549b2`.** This step exists because Step 4 has no fix to test yet: `infra/container_exec_kill.py` is absent from this tree, so there is nothing here that could kill an in-container process. It becomes runnable only after branch **`fix/pause-killswitch`, head `998cab5f608eb008a3adb70e5cd85143792877af`**, merges — that branch is the only place `infra/container_exec_kill.py` exists. Until it lands, record this step `SKIP — not runnable on this sha` (§1 R5).

- **ACTION:** with that branch merged, run S5's `sleep 900 & echo $!` exec and press Pause at `t0`; record the in-container pid from the tool result. Sample `ps` **inside the container** at `t2` (right after the tool result) and again at `t2 + 60 s`. `$CTR` is pinned as in Step 4.
- **INSTRUMENT (mandatory):** start an **in-container watcher** before pressing Pause — a loop that samples `ps -o pid,etime,args -e` with UTC timestamps (`date -u +%FT%T.%3NZ`) and appends each sample to a file inside the container every 1–2 s. The watcher exists so that a `t2` sample exists **even if nothing is alive to ask afterwards**: a `docker exec ps` fired at a process that is already gone is indistinguishable from a `docker exec` that failed, and the sample on disk is what separates the two. Paste the file (or its samples from `t0 − 5 s` to `t2 + 65 s`) as evidence.
- **PASS:** the in-container pid is **gone at `t2` and still gone at `t2 + 60 s`**, and the pause returned within the branch's bounded budget — `TERM_GRACE 2.0 + KILL_DEADLINE 5.0 + 2.0 = 9.0 s`. When the deadline path is exercised, its receipt must carry **no `survivors` key**: the branch deliberately does not claim survivors it could not verify. Check that key set against the merged branch before recording a PASS — it cannot be checked on `2e7549b2`.
- **FAIL:** the pid is alive at `t2`, or alive again at `t2 + 60 s`; the pause takes longer than 9.0 s; or a deadline receipt names `survivors`.
- **A fast pause is NOT evidence on its own.** A pause returning in 200 ms while `sleep 900` still runs is precisely DEFECT A; speed measures the *wait*, and only the pid's absence measures the *process*. Record the pid, the two samples, the wall-clock return time, and the receipt verbatim.

### Step 5 — Stop during a `docker build`

- **ACTION:** measure a slow build's normal duration first; then start it again and press Stop at `t0`.
- **OBSERVE:** does the build stop; does the tool return; does the press appear to do anything at all.
- **DISK EVIDENCE:** build-log tail; `$SERVER_LOG` around `t0`; **`docker ps` for the build container at `t0 + 2 s` — MANDATORY** (§6 R2). On this tree the envelope cannot distinguish "the build stopped" from "the client stopped watching the build".
- **PASS (post-fix):** the build aborts within 2 s of `t0` and the tool returns a non-`ok` result naming the interruption. **On this tree that sentence is satisfied by a build that keeps running**, so the PASS is not decidable from the tool result: it is decidable only from the mandatory `docker ps` sample — the build container must be gone or exited at `t0 + 2 s`.
- **FAIL:** the `docker ps` sample at `t0 + 2 s` still shows the build container running, whatever the envelope says.
- **Today — DEFECT B IS FIXED ON `2e7549b2`.** The build interrupt poll the previous revision called missing now exists end to end: `tools/container_control.py:925` (`ContainerBuildTool.execute`) derives the turn's interruption reason (`_build_interrupt_reason`, `:902-923`) and threads it through the seam at `:932-936` (`manager.set_build_interrupt_predicate(...)`) → `infra/container_manager.py:4648` (`set_build_interrupt_predicate`), consumed once at `:4708-4720` and passed as `build_image(should_interrupt=...)` (`def build_image` `:4670`, forwarded at `:4840-4841`) → `infra/containers/executor.py:206` (`_run_image_build`), consulted once per pulled chunk at `:271-280`, which calls `_close_build_stream` (`:195`, invoked `:279`) and returns an outcome carrying `interrupted_reason` (`:117-122`, `:324-329`) → surfaced by `tools/container_control.py:941-955`.
  **SUPERSEDED (true on `1d6c50c3`):** "`docker build` has **no** pause or cancel poll. Path: `tools/container_control.py:885-895` → `build_image` (`infra/container_manager.py:4648`, `:4791`) → `infra/containers/executor.py:162` `_run_image_build` → a bare `for chunk in build_logs:` (`infra/containers/executor.py:209-211`). A four-minute build is uninterruptible, and no test references a paused build." That was the defect; it is kept here because it is the only record of what DEFECT B was.
- **The new false PASS — read this before recording.** The tool now says what actually happened: "The build was interrupted while its log stream was being read. The Docker daemon was NOT told to stop: the image may still be building." (`tools/container_control.py:950-954`; same sentence in the docstring `:881-885` and in `infra/container_manager.py:4699-4702`). So the PASS sentence above can be satisfied while the build continues, and the **documented FAIL is now unreachable** — nothing in the tool result separates the two. Consequence for the record: a recorder who reports "DEFECT B reproduced" on this tree has not read the code. What is reproducible is the *new* hazard — the read stopped, the daemon kept building — and it is reproduced **only** by the mandatory `docker ps` at `t0 + 2 s`. There is no kill handle for a build in flight (`infra/containers/executor.py:277-280`).

### Step 6 — Press Stop five times, count the grey banners

- **ACTION:** mid-turn, press Stop five times in about 3 s (`t0` … `t4`).
- **OBSERVE:** the number of distinct banner/toast messages; whether any state is duplicated; whether the session survives.
- **DISK EVIDENCE:** five timestamped screenshots; `$SERVER_LOG` stop lines; `status.json`.
- **PASS (post-fix):** exactly **one** operator-visible stop acknowledgement for the burst (idempotent), and the turn halts.
- **FAIL:** more than one banner, or zero, or any banner claiming worker(s) were stopped.
- **Today:** the count is **not yet measured** — this run establishes it, so record the number rather than a verdict on style. What is already fixed in code: Stop is turn-scoped. `tools/workspace/worker_thread.py:3441` (`def stop`) and `:3449` (`def detach`) set `_park_event` (`:3468`) and `_turn_cancel` (`:3474`) (**SUPERSEDED:** `:3379-3444` on `1d6c50c3`; `:3379-3444` on this tree is the WLM wiring), and `tests/test_stop_is_turn_scoped.py:177` asserts no worker of the session is killed (`kill_calls == 0`, `:188`) or detached (`stop_calls == 0`, `:192`) while the turn-level halt is still requested (`halt_calls == 1`, `:196`). Therefore a banner claiming workers were stopped is a FAIL independent of the count.

### Step 7 — Pause then immediately resume (race)

- **ACTION:** four trials — Pause at `t0`, Resume at `t0 + 0` s, `+0.2` s, `+0.5` s, `+2` s.
- **OBSERVE:** the final state must be *running*; no stale "Pausing…" receipt left behind.
- **DISK EVIDENCE:** `status.json` final state per trial; the envelope(s); `$SERVER_LOG` ordering of `pause_session` / `resume_session`.
- **PASS (post-fix):** final state running in all four trials and the turn continues.
- **FAIL:** ends paused; a stale receipt remains; the second press is silently dropped.
- **Today:** `bridge.pause()` returns the canonical delivery outcome synchronously (`web_ui/backend/bridge.py:2194-2243`; **SUPERSEDED:** `2194-2256` on `1d6c50c3`, a range that ran into `def resume` at `:2245`) → `tools/workspace/pause_delivery.py:199-230` (**SUPERSEDED:** `199-231`), and the frame text follows that outcome (`web_ui/backend/server.py:2300-2312`; an idle session keeps the pinned "⏸ Pausing…" receipt). A resume racing a pause is therefore only observable through the final `status.json` — measure all four. **But "final status running" is also exactly what a REFUSED pause produces** (`tools/workspace/worker_thread.py:3678-3685`: a pause on a worker that is no longer live touches no state and returns `False`), so record the wall-clock of press and envelope and each trial's pause outcome, not just the final disk state (§6 R3).

### Step 8 — Verdict parity between thread mode and process mode

- **ACTION:** run Step 3 once in thread mode and once in process mode, same command, same pause point.
- **OBSERVE:** the `status` string in each envelope — and the full key set, since the key sets differ too.
- **DISK EVIDENCE:** the two envelopes side by side.
- **PASS (post-fix):** identical key set and identical `status` for the same event.
- **FAIL (today, expected):** thread mode `status="interrupted"` (`tools/workspace/worker_thread.py:3194-3214`; key set `status`, `interrupted`, `reason`, `query_id`, `worker_name`, `elapsed_seconds`, `note`; **SUPERSEDED:** `:3130-3152`) vs process mode `status="paused"` (`:10463-10485`; **SUPERSEDED:** `:10376`). This parity FAIL is a real finding and survives the correction below.
- **Today — DEFECT C (evidence), corrected on this tree.** The paused envelope is `{error, note, worker_name, job_id, instance_id, instance_label, status:"paused", partial}` (`tools/workspace/worker_thread.py:10463-10485`; `status` at `:10478`). It now **carries a `partial` evidence block**: `"partial": _partial_evidence(thread)` at `:10484`, set beside `status` and never nested inside anything answer-shaped (`:10479-10483`; helper `def _partial_evidence` at `:2246`), pinned by `tests/test_paused_envelope_evidence.py:150-173` (`partial` is a sibling of `status` and no answer reaches the caller) and `:175-194` (`tool_calls` reported as an int, honestly `0` when none ran). It still carries no *answer* — that part of the old reading stands.
  **SUPERSEDED (true on `1d6c50c3`):** "the paused envelope … returns `{error, note, worker_name, job_id, instance_id, instance_label, status:"paused"}` and deliberately carries **no partial output** (`:10381-10384`). A turn that wrote five files reads identically to a turn that never started." On `2e7549b2` that clause is false, and a key-set comparison made against it would invent a mismatch that is not there. Record the keys you actually received, `partial` included.

### Step 9 — Hard kill — KNOWN-UNFIXED (do not file as a regression)

- **ACTION:** `kill -9` the worker process mid-turn.
- **OBSERVE:** what the UI shows; what is on disk after restart.
- **DISK EVIDENCE:** the journal, `context.json`, `status.json`, the turn's transcript.
- **PASS:** n/a — no pass rule exists for this step yet.
- **FAIL:** n/a.
- **Today — KNOWN-AND-UNFIXED:** an in-flight *turn* still does not survive a hard kill; the journal carries the query, not the work. Label the result `KNOWN-UNFIXED`.

---

## 4. Results table

One row per step. Fill during the run; this table is the record.

| # | Step | Observed (UTC) | Verdict | Envelope / banner (verbatim) | Evidence path | Defect / note |
|---|------|----------------|---------|------------------------------|---------------|---------------|
| 1 | Pause main agent mid-generation | | | | | |
| 2 | Resume + restate work | | | | | |
| 3 | Pause worker during container exec | | | | | |
| 4 | **Kill switch: process alive after tool returned?** | | | | | FAIL is the expected verdict on `2e7549b2` |
| 4b | (post-merge) in-container pid dead at `t2` and `t2+60 s` | — | NOT RUNNABLE | — | — | needs `fix/pause-killswitch` @ `998cab5f` |
| 5 | Stop during `docker build` | | | | | `docker ps` @ `t0+2 s` mandatory |
| 6 | Stop five times — banner count | | | | | |
| 7 | Pause + immediate resume (4 trials) | | | | | record per-trial pause outcome |
| 8 | Verdict parity: thread vs process | | | | | |
| 9 | Hard kill | | | | | KNOWN-UNFIXED |

Also record the four S7 anchors here — text found, value observed, line number observed:

| Anchor | Text found | Value observed | Line observed |
|---|---|---|---|
| `_WAIT_SLICE_SECONDS` | | | |
| `for chunk in build_logs` | | | |
| `PAUSE_WINDOW` | | | |
| `SLEEP_BUDGET` | | | |

---

## 5. What a PASS does not prove

A PASS proves the observable transitions (press → visible change → terminal state) and, at Step 4, the death of one named process. It does **not** prove that the worker remembers the interrupted turn — Step 2 reads a restatement, which is the agent's narration, not its state. It says nothing about builds other than the one you ran, and nothing about execs launched by a mechanism other than the exec tool. And it cannot test a workspace with no live operator: Pause and Stop are operator-initiated by construction, so every claim here is silent about unattended sessions. Report the protocol as covering exactly what §4 records, no more.

---

## 6. Recording requirements (the three false-pass risks)

Numbered R1–R3 here to match the review that requested them; they are **not** the §1 evidence rules. Each is mandatory — a run missing one of these does not produce a PASS, it produces a `SKIP`.

- **R1 — Wrong container, or absence with nothing to be absent.** Every container in the workspace carries `thoughtmachine.workspace_id` (`infra/container_manager.py:2367`), including the main agent's, so "the first container matching the workspace label" is not necessarily `w1`'s. Pin `$CTR` by `thoughtmachine.worker` (`:2390`; value `"<session_id>:<worker_name>"`, `:2381`) and confirm it equals the `container_id` in the Step 3 envelope. And require proof of existence before proof of absence: the S5 `echo $!` pid must have been **seen** at `t2` before any later absence is offered as evidence of a kill. **An absence in a container that never ran the command is indistinguishable from a PASS**, and a broken pipe (or a `docker exec` against a stopped container) reads as absence too.
- **R2 — The interrupted envelope arriving while the build continues.** On this tree a paused build returns `status="interrupted"` while the daemon keeps building (`tools/container_control.py:950-954`, `:881-885`; `infra/container_manager.py:4699-4702`; `infra/containers/executor.py:277-280`). The envelope is therefore not evidence of a stopped build: `docker ps` for the build container at `t0 + 2 s` is **mandatory** for Step 5, and without it the step is `SKIP`, not `PASS`.
- **R3 — `elapsed`, and "final status running", do not mean what they look like.** `elapsed` in the interrupted payload is `round(time.monotonic() - _wait_started, 3)` (`infra/container_manager.py:2717`), and `_wait_started` is stamped at `:2724` when the interruptible wait begins *after* the command was launched: it is time-since-launch, **not** press-to-result latency, and not a measure of how fast the pause was detected (the 0.5 s slice at `:2682` bounds only the detection delay). Record press and envelope wall-clock times yourself and never derive them from `elapsed`. Likewise, Step 7's "final status running" is **also what a REFUSED pause produces** (`tools/workspace/worker_thread.py:3678-3685`), so record each trial's pause outcome (acknowledged / refused / no-live-instance) alongside the wall-clock of press and envelope — not just the final disk state.
