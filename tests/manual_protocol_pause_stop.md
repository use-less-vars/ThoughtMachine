# Manual protocol — Pause and Stop

**Kind:** measurement device, for one operator and one engineer to run together. Not a checklist of intentions.
**Target tree:** `dev` @ `a6ae5087`. Every `file:line` anchor below was re-checked on that tree. If an anchor no longer points at what the sentence claims, the sentence is stale — not the code. **Superseded:** an earlier revision of this document was measured on `1d6c50c3`; those anchors are dead and two of its verdicts are inverted (see §0).
**Run:** date ______  operator ______  engineer ______  commit ______

---

## 0. Re-measured on `a6ae5087` — read this before running anything

**The rule: line numbers drift, values do not.** A stale `file:line` is a nuisance; a stale *value* is a lie. So every anchor below was re-read on `a6ae5087`, and where a number moved, the number is corrected here rather than left as a plausible-looking ghost. When the tree moves again, re-check the values first — S7 is the gate for that, and it fails loudly.

**What changed in this tree, and why two expected verdicts invert.** The exec-kill mechanism (`infra/container_exec_kill.py`, and `_kill_exec` in `infra/container_manager.py:2761`) and the pause-aware wait (`if _pause_requested():`, `infra/container_manager.py:2924`) are both present here. Their effect on this document is not cosmetic: Step 4 and Step 4b could not really be measured before — an interrupted wait abandoned the process, so there was no death to read — and they are measurable for the first time. The expected verdict at Step 4 therefore flips from **FAIL by design** to **PASS expected**: a FAIL there is no longer "the defect we came to see", it is a regression against `a6ae5087`. Step 5 inverts in a narrower way: the build *reader* now honours an interrupt predicate, while the Docker daemon is still never told to stop.

| Was | Is, on `a6ae5087` |
|---|---|
| Step 4 FAIL (today, expected) — "the process is alive" (DEFECT A) | **PASS expected**; the wait kills the payload (`tests/test_container_exec_interrupt.py:213`, pause variant `:256`) |
| Step 4b an aspiration with no receipt to read | **runnable** — the receipt exists and is the artefact the step saves |
| Step 5 FAIL (today, expected) — "the build runs to completion" (DEFECT B) | the reader stops and the result names the interruption; the daemon builds on, so `docker ps` is **mandatory**, not optional |
| DEFECT A / DEFECT B as current prose | SUPERSEDED — kept in place, labelled, so the run record shows what was expected and when |

Two things did **not** move, and must still be measured rather than assumed: the banner count (Step 6) and the `status` split between thread and process mode (Step 8).

---

## 1. Purpose and rules of evidence

We accept no claim that was not observed. Each step below records four things — the timestamp of the press, the on-screen result verbatim, the envelope JSON verbatim, and the disk evidence (file path plus the line that was read) — because the failures this protocol hunts are exactly the ones that leave no trace in the UI. A skip is not a pass. Every `PASS` rule below states what must become true *after the fixes in flight*; every step also states **today's known behaviour**, measured on this commit. Where today's behaviour fails the PASS rule, that FAIL is the measurement being taken, and must be recorded as "measured defect A/B/C", never as a new regression. **On `a6ae5087` this last sentence applies only to the steps §0 leaves defective** (6, 8, and the parity half of 4b); Steps 4 and 5 have inverted to PASS-expected, and a FAIL there *is* a new regression.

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

**S3 — worker disk slot.** `<workspace_dir>/workers/<session_id>/<instance_label>/status.json`, built in one place (`tools/workspace/worker_registry.py:239-271`, `WorkerRegistry.worker_dir` — the one place that builds it) and written by `tools/workspace/worker_thread.py:7176` (`_write_status_file`). Record its path and its `mtime` before each step.

**S4 — container identity.** `docker ps -a --filter label=thoughtmachine.workspace_id=$_WORKSPACE_ID --format '{{.ID}}\t{{.Names}}\t{{.Status}}'`; per-worker containers additionally carry `thoughtmachine.worker` (`infra/container_manager.py:2403` sets the workspace label, `:2426` sets `thoughtmachine.worker`; the label *value* `<session>:<worker>` is built at `:5991-5993`, shape noted at `:2417`). Record `$CTR`.

**S5 — the long command.** Through the container exec tool run `sleep 900 & echo $!`, so the in-container PID is visible in the tool result. That PID is the subject of Step 4.

**S6 — where the envelope surfaces.** Tool results render into the session transcript. The interrupted-exec payload shape is `infra/container_manager.py:2855-2877` (`status`, `interrupted`, `reason`, `exec`, `container_id`, `command`, `elapsed`, `exit_code`, `stdout`, `stderr`, `note`, plus a `kill` block only when a kill was attempted, `:2875-2876`); the paused worker-query envelope is `tools/workspace/worker_thread.py:10485-10507` (its `partial` block is `:10506`). Both are returned, never rendered as prose.

**S7 — prove the tree before you start.** For each of the five anchors the assertion is that the **text exists** and the **value equals** the expected value; the line number in the `#` comment is a hint written to the log, not part of the pass condition. If any anchor text is GONE or any value differs, the gate REFUSES HARD: record `SKIP — wrong tree` and run no step. (A gate that fires on doc rot only trains the operator to skip the gate.)

```
grep -n "_WAIT_SLICE_SECONDS = " infra/container_manager.py       # expect 2735: 0.5
grep -n "for chunk in build_logs" infra/containers/executor.py     # expect 266
grep -n "PAUSE_WINDOW = " tests/test_pause_in_flight_policy.py     # expect 73: 5.0
grep -n "SLEEP_BUDGET = " tests/test_pause_reaches_sleep_tool.py   # expect 47: 10.0
grep -n "KILL_DEADLINE_SECONDS = " infra/container_exec_kill.py     # expect 142: 5.0
```

The fifth line is not decoration — it is the only cheap way to tell from the tree whether the kill switch the whole of Step 4 depends on is present at all. The file must exist and the value must be `5.0`, with `TERM_GRACE_SECONDS = 2.0` (`:140`) beside it: those two plus a 2 s margin are what `_KILL_EXEC_WAIT_SECONDS` (`infra/container_manager.py:144`) budgets for one kill, so a different value changes Step 4's timing, not just its anchors.

---

## 3. The steps

Each step: **ACTION / OBSERVE / DISK EVIDENCE / PASS / FAIL / today's known behaviour**.

### Step 1 — Pause the main agent mid-generation

- **ACTION:** give the main agent a prompt that streams for more than 60 s; press Pause about 10 s into streaming. Record `t0` = press.
- **OBSERVE:** button state; banner text; whether streaming stops mid-token; whether any dialog appears.
- **DISK EVIDENCE:** `$SERVER_LOG` lines around `t0` (the `pause_session` branch); the `status.json` of the main worker (`mtime` + content); the frame's `pause` object, which the server sends on the same frame (`web_ui/backend/server.py:2306-2312`: frame built `:2306-2309`, `frame["pause"] = outcome.as_dict()` `:2310-2311`, sent `:2312`).
- **PASS:** first visible UI change within 2 s of `t0` (measured, not estimated); generation stops; exactly one banner; the frame's `pause` outcome reports `status="acknowledged"` with `delivered=true` when a live worker was signalled (`tests/test_pause_is_honest.py:110-133`; the `status == "acknowledged"` assertion is `:122`, `delivered is True` `:123`).
- **FAIL:** more than 2 s with no visible change *and* no server-log line timestamped at the press; zero banners; or an outcome of `refused` / `no-live-instance` while a live worker existed.
- **Today:** Pause is a WS frame, not HTTP. `web_ui/backend/server.py:2295-2312` (`elif command == "pause_session":` at `:2295`) calls `bridge.pause()` inline on the asyncio loop (`outcome = bridge.pause()` at `:2305`), then `await ws.send_json(...)` at `:2312`. The frontend is fire-and-forget: `web_ui/frontend/src/components/QueryBar.jsx:389` sends `sendCommand('pause_session', {})`, and `web_ui/frontend/src/components/SessionTab.jsx:364-380` only guards the transport (stale session, socket not OPEN) — nothing awaits a worker. So a UI stall is **not** explained by the pause path; if you observe one, capture the three timestamps (press, server-log line, banner) and file it as *mechanism unidentified*. The worker side is non-blocking: `tools/workspace/worker_thread.py:3674` (`pause()`) sets `_pause_event` (`:3724`), clears `_resume_event` (`:3725`), writes the pause command, enters reading mode and queues the park sentinel — and a pause arriving at a stop-latched worker is refused outright, returning `False` without touching anything (`:3700-3707`).

### Step 2 — Resume and make it restate its work

- **ACTION:** press Resume; then ask: "state the last completed tool call and the next step you intended."
- **OBSERVE:** does it continue or restart; can it name the interrupted tool.
- **DISK EVIDENCE:** transcript before/after; `status.json` transition (paused → busy) with both `mtime`s.
- **PASS:** resumed within 2 s; the restatement matches the pre-pause transcript; the paused turn **continues** rather than silently restarting from scratch.
- **FAIL:** restarts the turn; cannot name the interrupted tool; resume accepted but the worker stays paused.
- **Today:** pause is "stop working, not stop existing" — the worker body is parked with containers and status intact (`tools/workspace/worker_thread.py:10485-10507`, note at `:10487-10493`). Memory of an interrupted turn is explicitly outside what this step can prove (§5).

### Step 3 — Pause a worker during a container exec

- **ACTION:** have `w1` run `sleep 900` through the container exec tool; wait until it is visibly running; press Pause at `t0`; `t1` = when the tool result appears.
- **OBSERVE:** the tool-result envelope; `w1`'s status; whether the UI claims the turn finished.
- **DISK EVIDENCE:** envelope JSON verbatim; `status.json`; `$SERVER_LOG` around `t0`.
- **PASS:** envelope `status="interrupted"`, `reason="paused"`, `interrupted=true`, non-null `container_id`, **and the operator's own wall clock `t1 - t0` (press → tool result) ≲ 1.0 s** — 0.5 s of that is the polling granularity that bounds detection (`_WAIT_SLICE_SECONDS = 0.5`, `infra/container_manager.py:2735`). The envelope's `elapsed` is **recorded, never asserted**: paste it verbatim into the §4 row and into the evidence file, and do not grade on it. Why: `elapsed` is `time.monotonic() - _wait_started` (`:2869`) and `_wait_started` is stamped at `:2910`, immediately after the exec thread starts (`:2717-2718`, nothing blocking in between) and read *after* the kill returns — so it measures launch → pause, not pause latency: a pause pressed 10 s in reads back `elapsed ≈ 10` and is **correct**, while the rival “residual of the last 0.5 s slice” reading is false (the loop keeps no per-slice timestamp). The pinned `assert elapsed < 5.0` (`tests/test_container_exec_interrupt.py:251`) is the *test's* wall clock (`:208`, cancel fired `delay=0.2` at `:200`) — the same quantity as `t1 - t0`, not the envelope field, so it licenses no bound on the field. Bounded-pause precedents already exist: `tests/test_pause_in_flight_policy.py` (`PAUSE_WINDOW = 5.0`, `:73`) and `tests/test_pause_reaches_sleep_tool.py` (`SLEEP_BUDGET = 10.0`, `:47`).
- **FAIL:** the wait runs to the full timeout; the envelope claims completion with an `exit_code`; `reason` is `turn_cancelled` when only Pause was pressed.
- **Today:** the chunked wait polls every 0.5 s (`_WAIT_SLICE_SECONDS = 0.5`, `infra/container_manager.py:2735`) and returns on `if _pause_requested():` (`:2924`) with reason `"paused"` (`:2932-2935`) — and it does not merely stop *waiting*: see Step 4. Note the transport split you must record: thread mode returns `status="interrupted"` (`tools/workspace/worker_thread.py:3216`, dict `:3225-3236`, `status` at `:3226`), process mode returns `status="paused"` (`:10485-10507`, `:10500`).

### Step 4 — KILL SWITCH: is the process still alive inside the container after the tool returned?

*This is the most important line in this document.*

- **ACTION:** at `t2`, immediately after Step 3's tool result, read the death of the S5 PID with the `/proc` instrument **defined in Step 4b** — that step is the *how*, this step is the *whether*. Repeat at `t2 + 60 s`. Do **not** answer from `ps -e | grep 'sleep 900'`, and do not answer from `docker top`: Step 4b exists because that entry list can vanish while the payload it started keeps running.
- **OBSERVE:** whether the payload PID from S5 is still alive, and its `State:` line at each reading.
- **DISK EVIDENCE:** both timestamped `/proc/<pid>/status` outputs; the exec envelope verbatim with its `kill` block; `docker ps` for `$CTR`.
- **PASS (on `a6ae5087`):** no live payload at `t2` and none at `t2 + 60 s` — a pause that interrupts a process must end that process — **and** the envelope proves it: `status="interrupted"`, a `kill` block present (`infra/container_manager.py:2855-2877`, attached only when a kill was attempted, `:2875-2876`), `killed=true`, `$PID` in `signalled`, `survivors` empty.
- **FAIL (a regression against `a6ae5087`):** the payload is alive at `t2` or at `t2 + 60 s` while the envelope claims `status="interrupted"`; or the `kill` block is missing altogether; or the receipt names survivors. This was the *expected* behaviour before the kill switch landed. It is not expected here: record it as a regression, not as "DEFECT A observed".
- **Today — DEFECT A is SUPERSEDED:** the interrupted wait no longer abandons the process. `_kill_exec` (`infra/container_manager.py:2761`) runs the standalone kill helper (`infra/container_exec_kill.py`) against the wrapper token the exec was launched behind (`METHOD = "pidfile+tree"`, `:123`), and the caller budgets `_KILL_EXEC_WAIT_SECONDS` (`infra/container_manager.py:144`) for it; if that budget runs out the manager returns a *receipt* saying so instead of hanging (`:2818-2827`). The hard-timeout path is unchanged (`container.kill()` + `_drop_container`, `:2941-2945`; `_drop_container` still only removes registry entries, `:5373-5376`). What the code does *not* establish is that the payload — rather than the wrapper — died in **your** run: that is exactly what `signalled`, `survivors` and Step 4b's `/proc` reading are for. Never infer a death from `status="interrupted"` alone.

### Step 4b — Read the DEATH from `/proc`, not from the entry list

*Step 4 asks whether the process is alive. This step fixes how the answer must be read, because the entry list can lie.*

- **ACTION:** take the in-container PID recorded in S5 into `$PID` on the host, then run this **verbatim** at `t2` (immediately after Step 3's tool result) and again at `t2 + 60 s`:

```
PID=<the in-container pid printed by S5>
date -u +%FT%T.%3NZ; docker exec $CTR sh -c "sed -n '1,4p' /proc/$PID/status; [ -d /proc/$PID ] && echo ENTRY_PRESENT || echo ENTRY_GONE"
```

  Paste both outputs with their timestamps. Do **not** substitute `docker exec $CTR ps -e | grep`, and do not answer from `docker top`.
- **OBSERVE:** the `State:` line of `/proc/<pid>/status` for **that** PID, and the `ENTRY_PRESENT` / `ENTRY_GONE` word on the next line.
- **DISK EVIDENCE:** the two timestamped outputs; then the receipt the run left behind — the exec envelope's own fields (`infra/container_manager.py:2855-2877`: `status`, `interrupted`, `reason`, `exec`, `container_id`, `command`, `elapsed`, `exit_code`, and the `kill` block at `:2875-2876`) and, in process mode, the paused envelope's `partial.kill` block (`tools/workspace/worker_thread.py:_partial_evidence`; keys `killed`, `method`, `pid`, `final_state`, `survivors`, `token`). Save the envelope verbatim as **`$EVIDENCE/step4b-envelope.json`** and record its path in §4 — that file, not the entry list, is what the fix will be verified against.
- **NOTE — there are two receipts, and only one of them always carries `survivors`.** The receipt this step reads is the **inner** one, produced by `infra/container_exec_kill.kill_exec` (`infra/container_exec_kill.py:433`): it always carries `survivors`, "an empty list when the whole set died" being a documented promise (`:73-75`), so here `survivors: []` *is* evidence of death and a non-empty list is evidence of survival. The **outer** receipt is different: when the wall-clock budget in `_KILL_EXEC_WAIT_SECONDS` (`infra/container_manager.py:144`) expires before the helper answers, `_kill_exec` deliberately returns a receipt with **no `survivors` key at all** (`:2818-2827`, comment `:2787-2791`) — the absence is the finding, "the death was not confirmed", and it is neither `[]` nor `null`. So: if the `kill` block you paste has `reason` starting `deadline exceeded` and no `survivors`, record the step UNCONFIRMED — it is not a PASS and not a FAIL — and do not read the missing key as either death or survival (`tests/test_container_exec_interrupt.py:412` pins precisely that absence, `assert "survivors" not in receipt` at `:446`). Two more keys are absent by design rather than by accident: `reaped` and `reason`, which a kill receipt carries only on the branch that owns them (`:536-541`).
- **PASS (what this tree must now produce):** the `State:` line reads `Z (zombie)` or `X (dead)`, **or** `ENTRY_GONE` is printed — and, when `ENTRY_GONE` is printed, the receipt's `pid` equals `$PID`, so the death you read is that of the same process. The receipt must show `killed=true` with `$PID` in `signalled` and `survivors` empty; a non-empty `survivors` is a FAIL even if the entry vanished.
- **FAIL:** `State:` still reads `S (sleeping)` or `R (running)` at `t2 + 60 s` — that is a REGRESSION against the merged kill switch, and it is DEFECT A returned (fixed on this tree at `a6ae5087` by `fix/pause-killswitch` @ `998cab5f608eb008a3adb70e5cd85143792877af`). Also a FAIL: `/proc/$PID/status` reads `S` while `grep` finds nothing, i.e. the entry list was used as evidence of death.
- **Today — why this step exists:** the exec is launched through a wrapper (`tail`-style entrypoint), so the **entry** you see in `ps` is the wrapper, not the payload. The wrapper can exit — and the entry vanish — while the payload it started keeps running, so "the process no longer appears in `ps`" is a **false positive for death**. `/proc/<pid>/status` is read from the process itself: `State: Z` means it exited and is awaiting reaping (`final_state:"Z"` in the receipt, `reaped:false` is normal — the pidfile is deliberately left stale), `State: X` means fully gone, `ENTRY_GONE` means the kernel dropped it. Only those three readings, or a receipt naming `$PID` as signalled, are evidence that a process died.

### Step 5 — Stop during a `docker build`

- **ACTION:** measure a slow build's normal duration first; then start it again and press Stop at `t0`.
- **OBSERVE:** does the build stop; does the tool return; does the press appear to do anything at all.
- **DISK EVIDENCE:** build-log tail; `$SERVER_LOG` around `t0`; `docker ps` for the build container — and that `docker ps` output is **mandatory**, timestamped, both before and *after* the tool returns. A Step 5 verdict recorded without it is a `SKIP`.
- **PASS (on `a6ae5087`):** the tool returns a non-`ok` result naming the interruption within 2 s of `t0`, and the build-log tail stops growing. The daemon may still be building, and that is recorded from `docker ps`, not waited out.
- **FAIL (a regression against `a6ae5087`):** the tool returns `ok` / completion, or the build-log tail keeps growing while no interruption is named. That was the expected behaviour before the interrupt predicate landed; it is not expected here.
- **Today — DEFECT B is SUPERSEDED (fixed in the reader, not in the daemon):** `tools/container_control.py:925` `execute` installs the predicate through the manager seam `set_build_interrupt_predicate` (`infra/container_manager.py:4832`; consumed once at `:4899-4904`) and calls `manager.build_image(tag=..., nocache=...)` (`:4854`), which forwards `should_interrupt` into the build kwargs (`:5024-5025`). The reader is `infra/containers/executor.py:206` `_run_image_build`: it checks the predicate inside the `for chunk in build_logs:` loop (`:266-276`), then closes the stream (`_close_build_stream`, `:279`), breaks (`:280`) and returns `interrupted_reason` (`:324-328`). The returned text says the Docker daemon was **NOT** told to stop (`tools/container_control.py:950-954`; the manager's own note at `infra/container_manager.py:4885-4886`, log line `:5059`), and the standing limit — "no kill handle for a build in flight" — is documented at `infra/containers/executor.py:94-100`. Two consequences to record: the image may still be building after the tool returned (hence the mandatory `docker ps`), and a second press inside the same build is expected to do nothing.

### Step 6 — Press Stop five times, count the grey banners

- **ACTION:** mid-turn, press Stop five times in about 3 s (`t0` … `t4`).
- **OBSERVE:** the number of distinct banner/toast messages; whether any state is duplicated; whether the session survives.
- **DISK EVIDENCE:** five timestamped screenshots; `$SERVER_LOG` stop lines; `status.json`.
- **PASS (post-fix):** exactly **one** operator-visible stop acknowledgement for the burst (idempotent), and the turn halts.
- **FAIL:** more than one banner, or zero, or any banner claiming worker(s) were stopped.
- **Today:** the count is **not yet measured** — this run establishes it, so record the number rather than a verdict on style. What is already fixed in code: Stop is turn-scoped. `tools/workspace/worker_thread.py:3463` (`stop()`, which delegates to `detach()` at `:3471`) sets `_park_event` (`:3490`), clears `_resume_event` (`:3491`) and sets `_turn_cancel` (`:3496`); `tests/test_stop_is_turn_scoped.py:177` (`test_request_stop_kills_no_worker_of_the_session`) pins what Stop must not touch: `worker.kill_calls == 0` (`:188`), `worker.stop_calls == 0` (`:192`), `controller.halt_calls == 1` (`:196`). Therefore a banner claiming workers were stopped is a FAIL independent of the count.

### Step 7 — Pause then immediately resume (race)

- **ACTION:** four trials — Pause at `t0`, Resume at `t0 + 0` s, `+0.2` s, `+0.5` s, `+2` s.
- **OBSERVE:** the final state must be *running*; no stale "Pausing…" receipt left behind.
- **DISK EVIDENCE:** `status.json` final state per trial; the envelope(s); `$SERVER_LOG` ordering of `pause_session` / `resume_session`.
- **PASS (post-fix):** final state running in all four trials and the turn continues.
- **FAIL:** ends paused; a stale receipt remains; the second press is silently dropped.
- **Today:** `bridge.pause()` returns the canonical delivery outcome synchronously (`web_ui/backend/bridge.py:2194-2243`, `pause()`; `resume()` begins at `:2245` → `tools/workspace/pause_delivery.py:199-229`, `pause_session_workers`), and the frame text follows that outcome (`web_ui/backend/server.py:2295-2312`; an idle session keeps the pinned "⏸ Pausing…" receipt). A resume racing a pause is therefore only observable through the final `status.json` — measure all four.

### Step 8 — Verdict parity between thread mode and process mode

- **ACTION:** run Step 3 once in thread mode and once in process mode, same command, same pause point.
- **OBSERVE:** the `status` string in each envelope.
- **DISK EVIDENCE:** the two envelopes side by side.
- **PASS (post-fix):** identical key set and identical `status` for the same event.
- **FAIL (today, expected):** thread mode `status="interrupted"` (`tools/workspace/worker_thread.py:3216`, `:3226`) vs process mode `status="paused"` (`:10485-10507`, `:10500`). This one did **not** invert with the fixes — measure it.
- **Today — DEFECT C, half superseded:** the paused envelope (`tools/workspace/worker_thread.py:10485-10507`) returns `{error, note, worker_name, job_id, instance_id, instance_label, status:"paused"}` (`:10486`-`:10500`), so the **`status` split this step measures still stands**. What has changed is the other half of the old finding: the envelope now carries `partial` as a **sibling** of `status`, never nested inside an answer (`:10506`, from `_partial_evidence`, `:2246`), whose keys are `tool_calls: int`, `last_tool: str|null` and — only when a paused exec receipt was actually published — `kill` (`:2314-2324`). `files_touched` is absent **by design**, not by omission (`:2278-2281`), so its absence is not a defect. Pinned by `tests/test_paused_envelope_evidence.py:153` (sibling, never nested) and `:255` (the `kill` block appears in BOTH directions: present with a receipt, absent without). A turn that wrote five files still cannot be told apart *by count* from one that never started — that is why `tool_calls` is recorded and not trusted. Record exactly what you received.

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
| 4 | **Kill switch: process alive after tool returned?** | | | | | |
| 4b | Read the death from `/proc/<pid>/status` (State Z/X) or `ENTRY_GONE` | | | | `$EVIDENCE/step4b-envelope.json` | |
| 5 | Stop during `docker build` | | | | | |
| 6 | Stop five times — banner count | | | | | |
| 7 | Pause + immediate resume (4 trials) | | | | | |
| 8 | Verdict parity: thread vs process | | | | | |
| 9 | Hard kill | | | | | KNOWN-UNFIXED |

**Reading this table on `a6ae5087`.** Step 4 is `PASS expected` here for the first time, so a FAIL in that row is a regression, not the defect the run was designed to find (§0). Step 4b is runnable rather than aspirational — the artefact it asks for, `$EVIDENCE/step4b-envelope.json`, is what the verdict is read from. Step 5 is the one row where `docker ps` is mandatory evidence even on a PASS, because a reader that stopped is not a build that stopped. And if S7's five anchors do not match, the run is `SKIP` on the wrong commit: record the mismatch in the last column and stop, rather than reporting verdicts measured on another tree.

| Anchor this table depends on | File:line | Expected | What it proves |
|---|---|---|---|
| `_WAIT_SLICE_SECONDS` | `infra/container_manager.py:2735` | `0.5` | Step 3's `elapsed` bound is one poll slice, not a guess |
| `for chunk in build_logs` | `infra/containers/executor.py:266` | the loop body carries the predicate check (`:267-276`) | Step 5 can be run at all |
| `PAUSE_WINDOW` | `tests/test_pause_in_flight_policy.py:73` | `5.0` | the pinned in-flight pause bound |
| `SLEEP_BUDGET` | `tests/test_pause_reaches_sleep_tool.py:47` | `10.0` | the pinned sleep-tool bound |
| `KILL_DEADLINE_SECONDS` | `infra/container_exec_kill.py:142` | `5.0`, with `TERM_GRACE_SECONDS = 2.0` (`:140`) | the kill switch Step 4 measures exists |

---

## 5. What a PASS does not prove

A PASS proves the observable transitions (press → visible change → terminal state) and, at Step 4, the death of one named process. It does **not** prove that the worker remembers the interrupted turn — Step 2 reads a restatement, which is the agent's narration, not its state. It says nothing about builds other than the one you ran, and nothing about execs launched by a mechanism other than the exec tool. And it cannot test a workspace with no live operator: Pause and Stop are operator-initiated by construction, so every claim here is silent about unattended sessions. It also proves nothing about the build daemon: a Step 5 PASS is a claim about the *reader* that stopped reading, which is why that row is unrecordable without a timestamped `docker ps` beside it. Report the protocol as covering exactly what §4 records, no more.

---

## 6. Recording requirements for this run

Three things must exist on disk when the run ends. A run without them is not recordable, whatever the banners said.

- **R1 — four artefacts per step, and nothing counts in their place.** For every step: (a) the UTC press timestamp `t0` from `date -u +%FT%T.%3NZ`; (b) the screen quoted verbatim (banner text, button state); (c) the envelope pasted whole into a file under `$EVIDENCE/`, not summarised into a sentence; (d) the disk line you read, named as `file:line` in the §4 row. §1 already says this; it is repeated here because it is the requirement runs actually miss.
- **R2 — the Step 4b envelope is a saved file, not a pasted summary.** `$EVIDENCE/step4b-envelope.json` must hold the envelope as it arrived — `kill` block included — for **both** readings (`t2` and `t2 + 60 s`). The verdict is read from that file and from the `/proc/<pid>/status` `State:` line, never from `ps`. If the `kill` block carries `reason` starting `deadline exceeded` and no `survivors`, the row records **UNCONFIRMED**: that is neither a PASS nor a FAIL, and the missing key must not be quoted as `[]` or `null`.
- **R3 — the Step 5 build container is named, not assumed.** `docker ps --filter label=thoughtmachine.workspace_id=$_WORKSPACE_ID` output, timestamped, pasted next to the tool result *after* that result has returned. A Step 5 PASS with no `docker ps` line is a `SKIP`, because it cannot distinguish "the reader stopped" from "the build stopped".

The record is the four artefacts plus this table plus these three files. If those exist, the run happened; if they do not, it did not, and no amount of narration changes that.
