# Manual protocol — Pause and Stop

**Kind:** measurement device, for one operator and one engineer to run together. Not a checklist of intentions.
**Target tree:** `dev` @ `1d6c50c3`. Every `file:line` anchor below was checked on that tree. If an anchor no longer points at what the sentence claims, the sentence is stale — not the code.
**Run:** date ______  operator ______  engineer ______  commit ______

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

**S1 — capture the server log.** Launch the backend yourself with output redirected to a file; call it `$SERVER_LOG`. The Pause path's server side is `web_ui/backend/server.py:2295-2313`, so every press must produce a line in that log. If you cannot name `$SERVER_LOG`, Steps 1 and 3 are `SKIP`.

**S2 — note identifiers.** Session id `$_SESSION`, workspace id `$_WORKSPACE_ID`, and the worker slot label (`default` for the first instance).

**S3 — worker disk slot.** `<workspace_dir>/workers/<session_id>/<instance_label>/status.json`, built in one place (`tools/workspace/worker_registry.py:239-253`) and written by `tools/workspace/worker_thread.py:7092`. Record its path and its `mtime` before each step.

**S4 — container identity.** `docker ps -a --filter label=thoughtmachine.workspace_id=$_WORKSPACE_ID --format '{{.ID}}\t{{.Names}}\t{{.Status}}'`; per-worker containers additionally carry `thoughtmachine.worker` (`infra/container_manager.py:2367`, `:2390`). Record `$CTR`.

**S5 — the long command.** Through the container exec tool run `sleep 900 & echo $!`, so the in-container PID is visible in the tool result. That PID is the subject of Step 4.

**S6 — where the envelope surfaces.** Tool results render into the session transcript. The interrupted-exec payload shape is `infra/container_manager.py:2708-2722` (`status`, `interrupted`, `reason`, `exec`, `container_id`, `command`, `elapsed`, `exit_code`, `stdout`, `stderr`, `note`); the paused worker-query envelope is `tools/workspace/worker_thread.py:10376-10410`.

**S7 — prove the tree before you start.** All four must match, or stop and re-run on the right commit:

```
grep -n "_WAIT_SLICE_SECONDS = " infra/container_manager.py      # expect 2682: 0.5
grep -n "for chunk in build_logs" infra/containers/executor.py    # expect 210
grep -n "PAUSE_WINDOW = " tests/test_pause_in_flight_policy.py    # expect 73: 5.0
grep -n "SLEEP_BUDGET = " tests/test_pause_reaches_sleep_tool.py  # expect 47: 10.0
```

---

## 3. The steps

Each step: **ACTION / OBSERVE / DISK EVIDENCE / PASS / FAIL / today's known behaviour**.

### Step 1 — Pause the main agent mid-generation

- **ACTION:** give the main agent a prompt that streams for more than 60 s; press Pause about 10 s into streaming. Record `t0` = press.
- **OBSERVE:** button state; banner text; whether streaming stops mid-token; whether any dialog appears.
- **DISK EVIDENCE:** `$SERVER_LOG` lines around `t0` (the `pause_session` branch); the `status.json` of the main worker (`mtime` + content); the frame's `pause` object, which the server sends on the same frame (`web_ui/backend/server.py:2312-2313`).
- **PASS:** first visible UI change within 2 s of `t0` (measured, not estimated); generation stops; exactly one banner; the frame's `pause` outcome reports `status="acknowledged"` with `delivered=true` when a live worker was signalled (`tests/test_pause_is_honest.py:110-133`).
- **FAIL:** more than 2 s with no visible change *and* no server-log line timestamped at the press; zero banners; or an outcome of `refused` / `no-live-instance` while a live worker existed.
- **Today:** Pause is a WS frame, not HTTP. `web_ui/backend/server.py:2295-2313` calls `bridge.pause()` inline on the asyncio loop, then `await ws.send_json(...)`. The frontend is fire-and-forget: `web_ui/frontend/src/components/QueryBar.jsx:369` sends `sendCommand('pause_session', {})`, and `web_ui/frontend/src/components/SessionTab.jsx:364-380` only guards the transport (stale session, socket not OPEN) — nothing awaits a worker. So a UI stall is **not** explained by the pause path; if you observe one, capture the three timestamps (press, server-log line, banner) and file it as *mechanism unidentified*. The worker side is non-blocking: `tools/workspace/worker_thread.py:3590-3712` sets `_pause_event`, clears `_resume_event`, writes the pause command, enters reading mode and queues the park sentinel.

### Step 2 — Resume and make it restate its work

- **ACTION:** press Resume; then ask: "state the last completed tool call and the next step you intended."
- **OBSERVE:** does it continue or restart; can it name the interrupted tool.
- **DISK EVIDENCE:** transcript before/after; `status.json` transition (paused → busy) with both `mtime`s.
- **PASS:** resumed within 2 s; the restatement matches the pre-pause transcript; the paused turn **continues** rather than silently restarting from scratch.
- **FAIL:** restarts the turn; cannot name the interrupted tool; resume accepted but the worker stays paused.
- **Today:** pause is "stop working, not stop existing" — the worker body is parked with containers and status intact (`tools/workspace/worker_thread.py:10376-10410` note). Memory of an interrupted turn is explicitly outside what this step can prove (§5).

### Step 3 — Pause a worker during a container exec

- **ACTION:** have `w1` run `sleep 900` through the container exec tool; wait until it is visibly running; press Pause at `t0`; `t1` = when the tool result appears.
- **OBSERVE:** the tool-result envelope; `w1`'s status; whether the UI claims the turn finished.
- **DISK EVIDENCE:** envelope JSON verbatim; `status.json`; `$SERVER_LOG` around `t0`.
- **PASS:** envelope `status="interrupted"`, `reason="paused"`, `interrupted=true`, non-null `container_id`, and `elapsed` < 1.0 s (one 0.5 s poll slice plus scheduling — `infra/container_manager.py:2682`; the pinned regression bound in `tests/test_container_exec_interrupt.py:156` is `< 5.0`). Bounded-pause precedents already exist: `tests/test_pause_in_flight_policy.py` (`PAUSE_WINDOW = 5.0`, `:73`) and `tests/test_pause_reaches_sleep_tool.py` (`SLEEP_BUDGET = 10.0`, `:47`).
- **FAIL:** the wait runs to the full timeout; the envelope claims completion with an `exit_code`; `reason` is `turn_cancelled` when only Pause was pressed.
- **Today:** the chunked wait polls every 0.5 s (`_WAIT_SLICE_SECONDS = 0.5`, `infra/container_manager.py:2682`) and returns on `_pause_requested()` with reason `"paused"` (`:2742-2749`). Note the transport split you must record: thread mode returns `status="interrupted"` (`tools/workspace/worker_thread.py:3130-3152`), process mode returns `status="paused"` (`:10376`).

### Step 4 — KILL SWITCH: is the process still alive inside the container after the tool returned?

*This is the most important line in this document.*

- **ACTION:** at `t2`, immediately after Step 3's tool result: `docker exec $CTR ps -o pid,etime,args -e | grep 'sleep 900'`. Repeat at `t2 + 60 s`. Also `docker top $CTR`.
- **OBSERVE:** whether a `sleep 900` process exists, and its `etime`.
- **DISK EVIDENCE:** both `ps` outputs pasted with their timestamps; `docker top` output.
- **PASS (post-fix):** no live `sleep 900` at `t2` and none at `t2 + 60 s` — a pause that interrupts a process must end that process.
- **FAIL (today, expected):** the process is alive at `t2` and still alive at `t2 + 60 s`. This is DEFECT A, the kill switch.
- **Today — DEFECT A:** an interrupted exec abandons only the **wait**. `infra/container_manager.py:2730-2749` says so in its own note ("still be running: interrupting the wait cannot kill a process that was never launched as a killable handle"), and `tests/test_container_exec_interrupt.py:133` pins the wait returning promptly *without killing* (`:156`). The only kill is the hard-timeout path (`infra/container_manager.py:2762-2769` → `container.kill()` + `_drop_container`, and `_drop_container` itself only removes registry entries, `:5119-5122`). So: the tool returns, the process keeps running, unobserved. A FAIL here is the measurement, not a mistake.

### Step 4b — Read the DEATH from `/proc`, not from the entry list

*Step 4 asks whether the process is alive. This step fixes how the answer must be read, because the entry list can lie.*

- **ACTION:** take the in-container PID recorded in S5 into `$PID` on the host, then run this **verbatim** at `t2` (immediately after Step 3's tool result) and again at `t2 + 60 s`:

```
PID=<the in-container pid printed by S5>
date -u +%FT%T.%3NZ; docker exec $CTR sh -c "sed -n '1,4p' /proc/$PID/status; [ -d /proc/$PID ] && echo ENTRY_PRESENT || echo ENTRY_GONE"
```

  Paste both outputs with their timestamps. Do **not** substitute `docker exec $CTR ps -e | grep`, and do not answer from `docker top`.
- **OBSERVE:** the `State:` line of `/proc/<pid>/status` for **that** PID, and the `ENTRY_PRESENT` / `ENTRY_GONE` word on the next line.
- **DISK EVIDENCE:** the two timestamped outputs; then the receipt the run left behind — the exec envelope's own fields (`infra/container_manager.py:2708-2722`: `status`, `interrupted`, `reason`, `exec`, `container_id`, `command`, `elapsed`, `exit_code`) and, in process mode, the paused envelope's `partial.kill` block (`tools/workspace/worker_thread.py:_partial_evidence`; keys `killed`, `method`, `pid`, `final_state`, `survivors`, `token`). Save the envelope verbatim as **`$EVIDENCE/step4b-envelope.json`** and record its path in §4 — that file, not the entry list, is what the fix will be verified against.
- **PASS (post-fix):** the `State:` line reads `Z (zombie)` or `X (dead)`, **or** `ENTRY_GONE` is printed — and, when `ENTRY_GONE` is printed, the receipt's `pid` equals `$PID`, so the death you read is that of the same process. The receipt must show `killed=true` with `$PID` in `signalled` and `survivors` empty; a non-empty `survivors` is a FAIL even if the entry vanished.
- **FAIL:** `State:` still reads `S (sleeping)` or `R (running)` at `t2 + 60 s` — DEFECT A stands. Also a FAIL: `/proc/$PID/status` reads `S` while `grep` finds nothing, i.e. the entry list was used as evidence of death.
- **Today — why this step exists:** the exec is launched through a wrapper (`tail`-style entrypoint), so the **entry** you see in `ps` is the wrapper, not the payload. The wrapper can exit — and the entry vanish — while the payload it started keeps running, so "the process no longer appears in `ps`" is a **false positive for death**. `/proc/<pid>/status` is read from the process itself: `State: Z` means it exited and is awaiting reaping (`final_state:"Z"` in the receipt, `reaped:false` is normal — the pidfile is deliberately left stale), `State: X` means fully gone, `ENTRY_GONE` means the kernel dropped it. Only those three readings, or a receipt naming `$PID` as signalled, are evidence that a process died.

### Step 5 — Stop during a `docker build`

- **ACTION:** measure a slow build's normal duration first; then start it again and press Stop at `t0`.
- **OBSERVE:** does the build stop; does the tool return; does the press appear to do anything at all.
- **DISK EVIDENCE:** build-log tail; `$SERVER_LOG` around `t0`; `docker ps` for the build container.
- **PASS (post-fix):** the build aborts within 2 s of `t0` and the tool returns a non-`ok` result naming the interruption.
- **FAIL (today, expected):** the build runs to completion and Stop has no visible effect on it.
- **Today — DEFECT B:** `docker build` has **no** pause or cancel poll. Path: `tools/container_control.py:885-895` → `build_image` (`infra/container_manager.py:4648`, `:4791`) → `infra/containers/executor.py:162` `_run_image_build` → a bare `for chunk in build_logs:` (`infra/containers/executor.py:209-211`). A four-minute build is uninterruptible, and no test references a paused build.

### Step 6 — Press Stop five times, count the grey banners

- **ACTION:** mid-turn, press Stop five times in about 3 s (`t0` … `t4`).
- **OBSERVE:** the number of distinct banner/toast messages; whether any state is duplicated; whether the session survives.
- **DISK EVIDENCE:** five timestamped screenshots; `$SERVER_LOG` stop lines; `status.json`.
- **PASS (post-fix):** exactly **one** operator-visible stop acknowledgement for the burst (idempotent), and the turn halts.
- **FAIL:** more than one banner, or zero, or any banner claiming worker(s) were stopped.
- **Today:** the count is **not yet measured** — this run establishes it, so record the number rather than a verdict on style. What is already fixed in code: Stop is turn-scoped. `tools/workspace/worker_thread.py:3379-3444` (`stop()`/`detach()`) sets `_turn_cancel` and `_park_event`, and `tests/test_stop_is_turn_scoped.py:177` asserts no worker is killed (`halt_calls == 1`, `stop_calls == 0`). Therefore a banner claiming workers were stopped is a FAIL independent of the count.

### Step 7 — Pause then immediately resume (race)

- **ACTION:** four trials — Pause at `t0`, Resume at `t0 + 0` s, `+0.2` s, `+0.5` s, `+2` s.
- **OBSERVE:** the final state must be *running*; no stale "Pausing…" receipt left behind.
- **DISK EVIDENCE:** `status.json` final state per trial; the envelope(s); `$SERVER_LOG` ordering of `pause_session` / `resume_session`.
- **PASS (post-fix):** final state running in all four trials and the turn continues.
- **FAIL:** ends paused; a stale receipt remains; the second press is silently dropped.
- **Today:** `bridge.pause()` returns the canonical delivery outcome synchronously (`web_ui/backend/bridge.py:2194-2256` → `tools/workspace/pause_delivery.py:199-231`), and the frame text follows that outcome (`web_ui/backend/server.py:2300-2313`; an idle session keeps the pinned "⏸ Pausing…" receipt). A resume racing a pause is therefore only observable through the final `status.json` — measure all four.

### Step 8 — Verdict parity between thread mode and process mode

- **ACTION:** run Step 3 once in thread mode and once in process mode, same command, same pause point.
- **OBSERVE:** the `status` string in each envelope.
- **DISK EVIDENCE:** the two envelopes side by side.
- **PASS (post-fix):** identical key set and identical `status` for the same event.
- **FAIL (today, expected):** thread mode `status="interrupted"` (`tools/workspace/worker_thread.py:3130-3152`) vs process mode `status="paused"` (`:10376`).
- **Today — DEFECT C (evidence):** the paused envelope (`tools/workspace/worker_thread.py:10376-10410`) returns `{error, note, worker_name, job_id, instance_id, instance_label, status:"paused"}` and deliberately carries **no partial output** (`:10381-10384`). A turn that wrote five files reads identically to a turn that never started. Record exactly what you received — the fix will be verified against this line.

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

---

## 5. What a PASS does not prove

A PASS proves the observable transitions (press → visible change → terminal state) and, at Step 4, the death of one named process. It does **not** prove that the worker remembers the interrupted turn — Step 2 reads a restatement, which is the agent's narration, not its state. It says nothing about builds other than the one you ran, and nothing about execs launched by a mechanism other than the exec tool. And it cannot test a workspace with no live operator: Pause and Stop are operator-initiated by construction, so every claim here is silent about unattended sessions. Report the protocol as covering exactly what §4 records, no more.
