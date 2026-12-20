# Signal Wait -- one wait shape for sleep, join, pause/stop and resource wake -- design plan (2026-12-18)

## 1. Status

- **[PLAN]** read-only design pass. No product code, no KB edit, no commit.
- Date 2026-12-18, base `dev` 7c6b7c36, branch `docs/signal-wait-design-2026-12-18`.
- Legend: **[MEASURED]** read in this tree in this pass, cited `path:line`; **[INFERRED]** follows from measured code, no line states it; **[PLAN]** a proposal, no code exists.
- Sources read: `tools/sleep_tool.py`, `tools/cancellation.py`, `tools/host_solver_tool.py`, `tools/workspace/job_registry.py`, `tools/workspace/notice_delivery.py`, `tools/workspace/worker_thread.py` (the `join` handler and the command-channel region only), `thoughtmachine/host_port.py`, `docs/DESIGN_RESOURCES.md`, `docs/DESIGN_INNER_SIGNALLING.md` (section 3 only), `tests/test_job_registry_wake.py`, `tests/test_host_port_stop.py`, `tests/test_host_solver_async_no_pause.py`.
- Named but NOT read here: `agent/core/agent.py`, `thoughtmachine/timebudget.py`, the `command.json` writer side (`web_ui/backend/workspace_routes.py:438`), and `docs/DESIGN_INNER_SIGNALLING.md` sections 1, 2 and 4-6. Nothing below rests on them.
- Relation to the bus already designed: `docs/DESIGN_INNER_SIGNALLING.md:445` proposes ONE spine carrying control decisions, with a per-scope `seq` allocator (`docs/DESIGN_INNER_SIGNALLING.md:516`). This page is the WAITER side of that spine, kept in-process, and does not restate the publisher side; the two must be reconciled before either is built (question 8).

## 2. Today, measured

> **SUPERSEDED (2026-12-19: the async door has both hooks, and the bus exists).** The table row "`host_run_async` carries NEITHER hook", I6, the residual in step 5 and the "no `signal_bus` in this tree" note no longer hold: #783 `1a77c238` gave `host_run_async` both `pause_event` and `stop_event` and landed `tools/signal_bus.py`, so the residual this design closes is already closed. See docs/engineer-plan-2026-12-18-resource-arc.md.

| Claim | Cite |
| --- | --- |
| `sleep` refuses a request over a 300 s cap rather than clamping it | `tools/sleep_tool.py:47`, `tools/sleep_tool.py:153` |
| `sleep` waits in 0.1 s slices and uses `Event.wait()`, not `time.sleep`, so a cancel wakes the slice | `tools/sleep_tool.py:51`, `tools/sleep_tool.py:204` |
| Pause is a SECOND event the controller owns; the tool resolves it and never sets it | `tools/cancellation.py:66`, `tools/sleep_tool.py:189` |
| Pause is checked first in the loop and returns `reason="paused"` | `tools/sleep_tool.py:197` |
| The ONE public pause accessor, and why there is no setter | `tools/cancellation.py:78` |
| Stop and pause are two different signals with two different consequences, never one event wearing two hats | `tools/cancellation.py:102` |
| `join` and `wait_for_job` are ONE handler, `_action_join` | `tools/workspace/worker_thread.py:8431`, `tools/workspace/worker_thread.py:11477` |
| The join wait is woken by the registry; the slice only bounds the non-registry re-checks | `tools/workspace/worker_thread.py:11668`, `tools/workspace/worker_thread.py:11671` |
| `WorkerJobRegistry` owns ONE condition variable | `tools/workspace/job_registry.py:471`, `tests/test_job_registry_wake.py:3` |
| The registry keeps a monotonic completion sequence; `completions_since` reads strictly above it | `tools/workspace/job_registry.py:81`, `tools/workspace/job_registry.py:435` |
| The notice projection keeps a per-session cursor and advances it only on a fate that KEEPS the text | `tools/workspace/notice_delivery.py:567`, `tools/workspace/notice_delivery.py:719` |
| The completion cursor is read-modify-written under the notice queue's own lock | `tools/workspace/notice_delivery.py:582`, `tools/workspace/notice_delivery.py:631` |
| The solver waiter re-reads the record after every wake: a spurious wake and a timeout slice are indistinguishable on purpose | `tools/host_solver_tool.py:296` |
| One watcher thread per solver job; the map entry is dropped BEFORE completion is published | `tools/host_solver_tool.py:245`, `tools/host_solver_tool.py:266`, `tools/host_solver_tool.py:279` |
| The synchronous port takes `pause_event` and `stop_event`; a stop is checked BEFORE a pause | `thoughtmachine/host_port.py:1058`, `thoughtmachine/host_port.py:1059`, `thoughtmachine/host_port.py:1131` |
| Pause never kills the child; its output is discarded and the POST row says `paused` | `thoughtmachine/host_port.py:1112` |
| `host_run_async` carries NEITHER hook: the named residual | `thoughtmachine/host_port.py:1273`, `tools/host_solver_tool.py:21` |
| `poll`, `wait` and `kill` converge on ONE finalisation and ONE POST audit row | `thoughtmachine/host_port.py:221`, `thoughtmachine/host_port.py:265`, `thoughtmachine/host_port.py:304` |
| A STOP is a request to kill: the wait is abandoned AND the process group terminated | `tools/cancellation.py:102`, `tests/test_host_port_stop.py:3` |
| The worker control channel is a FILE (`command.json`) polled per event | `tools/workspace/worker_thread.py:4929`, `tools/workspace/worker_thread.py:4926` |

**[MEASURED]** No module or symbol named `signal_bus`, `signal_publish` or `wake_channel` exists in this tree: a grep over `tools/`, `agent/`, `thoughtmachine/`, `tests/` in this pass returned zero matches. Everything in sections 3-5 is therefore new surface, not a rename.

## 3. (a) One wait shape: every wait is a wait on a named source

**[MEASURED]** Every wait in the tree today is the same three-step shape: block until a **named source** moves or a **deadline** passes, then **re-read the source** and decide. `sleep` blocks on a cancel token and a pause event and re-reads both every slice (`tools/sleep_tool.py:190-209`). `join` blocks on the registry's condition variable and re-reads the job record (`tools/workspace/worker_thread.py:11477`). `wait_for_solver_job` blocks on the same condition variable and re-reads the record, and says so: the predicate decides, never the wake (`tools/host_solver_tool.py:296`). Only the source differs.

**[INFERRED]** The seven things a caller waits for are therefore ONE shape, not seven:

1. timeout -- `sleep(seconds)` (`tools/sleep_tool.py:128`);
2. a worker finishing -- `join` / `wait_for_job` (`tools/workspace/worker_thread.py:8431`);
3. a solver job finishing -- `wait_for_solver_job` (`tools/host_solver_tool.py:290`);
4. a pause request -- `session:<sid>:pause` (`tools/cancellation.py:66`);
5. a stop request -- `session:<sid>:stop` (`tools/cancellation.py:102`);
6. a user click -- pause / stop / resume / query arriving from the UI (`tools/workspace/worker_thread.py:4929`);
7. a resource's ping-when-done -- the watcher thread that already knows the moment a child ends (`tools/host_solver_tool.py:237`).

**[MEASURED]** What is missing is not the waiting, it is the NAMING. Every one of those sources is reached today through a different private handle: a `threading.Event` bound on a thread (`tools/cancellation.py:66`), a registry condition variable (`tools/workspace/job_registry.py:471`), a `Popen` handle (`thoughtmachine/host_port.py:278`), a JSON file written into a worker directory (`tools/workspace/worker_thread.py:4929`). A caller that wants to wait on two of them has to write its own loop.

**[PLAN]** One named wait, so a caller says WHAT it waits on and HOW LONG, and never how to block.

Decisions:
- **D-a1** Does `sleep` become a wait on the timer channel, or stay as it is? Recommendation: stay as it is. `sleep` is the shape's degenerate case and its 0.1 s slice is load-bearing for pause latency (`tools/sleep_tool.py:197`); the primitive is added BESIDE it, not underneath it.
- **D-a2** Is a wait's source a name, or a callable predicate? Recommendation: a name (a channel, section 4). A predicate keeps the wake private to the tool that wrote it, which is the state today; a name can be published to by any producer and awaited by any waiter.
- **D-a3** Does the wait consume the signal it woke on? Recommendation: no. A waiter's cursor is its own; a second waiter at the same cursor sees the same advance. Consumption would make wait order load-bearing.

## 4. (b) The core model: channels, one monotonic sequence, waiters with a cursor

**[PLAN]** A **channel** is a `(scope, name)` pair with a **monotonic sequence** and the **last payload** published on it. The channel names this design needs:

| Channel | Published by | Awaited by |
| --- | --- | --- |
| `session:<sid>:pause` | controller / UI pause routing | `sleep`, `join`, the port's slice loop |
| `session:<sid>:stop` | controller / UI stop routing | the port's stop branch, worker teardown |
| `session:<sid>:user` | a user action in the UI | a turn that is waiting for the user |
| `worker:<name>:done` | worker terminal state | `join` / `wait_for_job` |
| `job:<id>:done` | the watcher thread of a resource job | whoever holds the job id |
| `timer` | nothing -- the deadline itself | `sleep` |

**[PLAN]** The bus is **in-process only**, at the same boundary as `WorkerJobRegistry`: a module-level singleton with one lock and one condition variable, exactly as the registry is today (`tools/workspace/job_registry.py:471`). No files, no sockets, no durability, no cross-process delivery. The file channel stays the carrier for a worker whose supervisor is another OS process (`docs/DESIGN_INNER_SIGNALLING.md:581`); it is a transport, not a second model.

**[PLAN]** The API is three calls and a cursor:

- `publish(channel, payload) -> seq` -- increments that channel's `seq`, stores the payload as the channel's last, and notifies waiters.
- `cursor(channel) -> seq` -- the waiter's position. Read BEFORE the first wait, so an advance between reading and blocking is not missed.
- `wait(channels=[...], cursor, timeout) -> {channel, seq, payload, timed_out}` -- blocks until ANY listed channel advances strictly past the cursor, or the deadline passes, and says which.

**[PLAN]** One condition variable for the whole bus, not one per channel: a waiter may be waiting on several channels at once, and a per-channel condition variable would make it a lock-ordering problem. This is the registry's own shape (`tools/workspace/job_registry.py:471`, `tests/test_job_registry_wake.py:3`): a spurious wake and a timeout slice are indistinguishable on purpose, so the predicate -- "has any channel advanced past my cursor?" -- decides, never the wake (`tools/host_solver_tool.py:296`).

**[PLAN]** The cursor discipline is not new: it is the one already shipped for worker completions. `completions_since(seq)` returns records strictly above the cursor (`tools/workspace/job_registry.py:435`); the notice projection advances its cursor only when the delivery reached a fate that keeps the text, so the same completions are never announced twice and never vanish (`tools/workspace/notice_delivery.py:567`, `tools/workspace/notice_delivery.py:719`). A wait cursor is that same position, held per waiter.

**[PLAN]** Sources publish to channels without knowing who is waiting:

| Source | Publish |
| --- | --- |
| timer expiry | nothing -- the deadline is the wait's own timeout |
| user UI action (pause / stop / resume / query) | `session:<sid>:pause`, `:stop`, `:user` |
| worker terminal state | `worker:<name>:done` |
| resource job completion or error | `job:<id>:done` |
| an explicit `signal_publish` tool call | any channel the caller names |

**[PLAN]** The tools become thin views of the one wait:

| Tool | Wait |
| --- | --- |
| `sleep(seconds)` | `wait(["timer"], timeout=seconds)` -- the timeout IS the success |
| `join(worker)` / `wait_for_job(job_id)` | `wait(["worker:<name>:done" / "job:<id>:done"], timeout=...)` |
| `wait_for_solver_job(job_id)` | already this shape: a predicate re-read with a bounded slice (`tools/host_solver_tool.py:290`) |
| join with the user | `wait(["session:<sid>:user"], timeout=...)` |

Decisions:
- **D-b1** One `seq` per channel, or one per bus? Recommendation: per channel. A cursor is compared against one channel; a global counter would make a waiter on `pause` wake for every worker completion.
- **D-b2** Does the channel keep only the LAST payload, or a bounded history? Recommendation: last payload only. History is the registry's job (`tools/workspace/job_registry.py:81`), and a channel that grew a log would become a second store to be kept honest.
- **D-b3** Who allocates `seq` when the publisher and the waiter are in different OS processes? Recommendation: nobody -- refused at the door, naming the layer. The in-process bus cannot order two processes' signals; that ordering belongs to the durable allocator the inner-signalling design names (`docs/DESIGN_INNER_SIGNALLING.md:516`).
- **D-b4** Is an unknown channel an error or an empty channel? Recommendation: the wait creates it at `seq` 0 and reports it as empty -- an un-published channel is a real state (nothing has happened yet), not a typo to be guessed at. A WAIT with no channels and no timeout is refused, since it can only block forever.

## 5. (c) Pause, stop and the wake channel: the two places the model touches shipped code

**[MEASURED]** Pause and stop are already two events with two different consequences -- pause abandons the wait and never kills, stop terminates the process group (`tools/cancellation.py:102`, `thoughtmachine/host_port.py:1112`). The synchronous port checks a stop BEFORE a pause in its slice loop, so when both are set the stop wins (`thoughtmachine/host_port.py:1131`).

**[PLAN]** Publishing a pause is a `publish("session:<sid>:pause", ...)`. The mid-call hook does NOT change: a wait loop that owns its own slicing still reads the one pause primitive from `active_pause_event()` (`tools/cancellation.py:78`) and polls it every slice. That loop is a specialised poll of the pause channel; rewriting it into a channel wait is a later slice, not this one.

**[MEASURED]** `host_run_async` takes neither a `pause_event` nor a `stop_event` (`thoughtmachine/host_port.py:1273`), and the solver's docstring says so in as many words: the async path carries no pause event, so a pause request cannot abandon the wait and only a Stop, a timeout or a session close kills the run (`tools/host_solver_tool.py:21`). This is the residual this design closes.

**[PLAN]** A resource's wake channel is a parameter, not a new tool: a spawn or run accepts `wake_channel` (default `job:<id>:done`), and the watcher thread -- the thread that already blocks on the child (`tools/host_solver_tool.py:237`) -- publishes there on completion or error. A worker or another resource waits on that channel by name; a resource can subscribe by name for its own wake.

**[MEASURED]** Order matters here and the tree already has an opinion: `_watch_solver_job` drops the job's map entry BEFORE it calls `registry.complete()` (`tools/host_solver_tool.py:266`, `tools/host_solver_tool.py:279`), and the waiter re-reads the record after every wake (`tools/host_solver_tool.py:296`).

**[INFERRED]** So the wake must be published AFTER the record is terminal, never before: a waiter woken before the fact would read a live record, decide "still running", and re-arm on a cursor that has already moved -- the advance would be lost.

Decisions:
- **D-c1** Does `host_run_async` gain `pause_event` / `stop_event` parameters (like `host_run`) or a channel name? Recommendation: the two events, matching `host_run`'s signature (`thoughtmachine/host_port.py:1058`). The port must not import the bus: the events are the boundary, and the controller binds them from the channel.
- **D-c2** Does a pause on an async run leave the child running forever? Recommendation: no -- an abandoned wait on a run nobody owns is a leak. A paused async run is reported `paused` in its ONE POST row and the handle is still the caller's to `kill()` (`thoughtmachine/host_port.py:304`).
- **D-c3** Is `wake_channel` additive to the registry notification, or a replacement? Recommendation: additive. `registry.complete()` keeps waking the existing waiters (`tools/host_solver_tool.py:279`), and the channel is a second wake for waiters that never read the registry.

## 6. (d) What this is not, and the smallest first slice

**Explicitly NOT building (post-V3) [PLAN]:**

- no cross-process, network or socket signal bus;
- no durable queue behind a channel -- a channel keeps only its last payload;
- no general workflow engine, no fan-out scheduling, no retry policy;
- no rewrite of the pollable tool loop or of `notice_delivery`: both keep working unchanged, and `notice_delivery` keeps its own cursor (`tools/workspace/notice_delivery.py:631`).

**Smallest slice, after this page is approved [PLAN]** -- no code exists today:

1. one `signal_bus` module: `publish` / `cursor` / `wait`, one lock, one condition variable;
2. `wait_for_solver_job` wired to it, with its predicate re-read unchanged (`tools/host_solver_tool.py:296`);
3. one generic wait tool over channels, and `signal_publish` for an agent or resource to publish;
4. `wake_channel` on the solver spawn path;
5. `pause_event` / `stop_event` on `host_run_async`, closing the residual at `thoughtmachine/host_port.py:1273`.

## 7. Invariants and the tests that name them

- **I1 the wake is never the verdict**: every waiter re-reads its source after a wake -- `tests/test_job_registry_wake.py`, `tests/test_host_solver_waiter.py` (`tools/host_solver_tool.py:296`).
- **I2 one condition variable per store**: the waiter blocks on the store's own notification, never on a sleep-poll -- `tests/test_job_registry_wake.py` (`tools/workspace/job_registry.py:471`).
- **I3 pause never kills; stop kills; a stop wins over a pause** -- `tests/test_host_port_pause_signal.py`, `tests/test_host_port_stop.py` (`thoughtmachine/host_port.py:1112`, `thoughtmachine/host_port.py:1131`).
- **I4 a pause is observed inside a sleep's slice, with no polling by the tool** -- `tests/test_pause_reaches_sleep_tool.py`, `tests/test_sleep_tool.py`.
- **I5 a cursor is a position, not a copy of state**: no snapshot of authority may outlive the moment it was true (`docs/DESIGN_RESOURCES.md:28`), and the cursor moves only on a fate that keeps the text -- `tests/test_notice_delivery_completions.py`, `tests/test_job_registry_event_completions.py`.
- **I6 the async door carries no pause or stop hook** -- today's measured fact, and the test that will have to change when D-c1 ships -- `tests/test_host_solver_async_no_pause.py`.
- **I7 a doc is versioned or it vanishes** -- `tests/test_gitignore_docs_tracking.py`, `tests/test_check_docs_tracked.py`.
- **I8 every citation points at a real file and a real line** -- `tests/test_verify_doc_citations.py`.
- **I9 a refusal names its layer** (R6, `docs/DESIGN_RESOURCES.md:104`, `docs/DESIGN_RESOURCES.md:102`), and **a skip is never a pass** (`docs/ONBOARDING.md:103`, `docs/DESIGN_CONTROL_AUTHORITY.md:57`); **I6 above is `refused` by design today, and must be reported as a refusal, never as a pass.**

## 8. Open questions for the operator

1. Add the primitive beside `sleep` and the registry wake rather than rewriting them (D-a1)? yes / no
2. Per-channel `seq`, last payload only, no history (D-b1, D-b2)? confirm / change
3. An in-process-only bus, with the cross-process case refused at the door (D-b3)? yes / no
4. An unknown channel starts empty at `seq` 0 rather than raising (D-b4)? yes / no
5. `host_run_async` gains `pause_event` / `stop_event` parameters, not an import of the bus (D-c1)? yes / no
6. A paused async run leaves the handle alive and reports `paused` in its one POST row (D-c2)? yes / no
7. `wake_channel` is additive to the registry notification, never a replacement (D-c3)? confirm / change
8. Does this in-process bus adopt the per-scope `seq` allocator the inner-signalling design describes (`docs/DESIGN_INNER_SIGNALLING.md:516`), or does it stay a separate counter until that bus exists? confirm / change
