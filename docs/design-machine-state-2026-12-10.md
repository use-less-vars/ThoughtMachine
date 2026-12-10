# Machine state: one question, four loops, one vocabulary

Design record for the machine-state work on branch `docs/gen70-hardening-and-machine-state`
(base `origin/dev` `efb98a16`). **Design only — no code in this PR.** Every `path:line` below was
read at that commit; both files and line numbers move, so a citation is only ever as good as the
commit it was read at. Anything not measured is labelled **HYPOTHESIS** and comes with the
measurement that would settle it.

## 0. The claim

Four loops in this tree answer the same question — *what is this machine doing right now?* — and
each of them answers it from its own private flag, at its own interval, with its own vocabulary:

| loop | where | interval | how it learns it was paused |
|---|---|---|---|
| A `send_query` | `tools/workspace/worker_thread.py:3396` | 0.5 s (`QUERY_WAIT_SLICE_SECONDS`, `tools/workspace/worker_thread.py:119`) | the caller's thread-local bindings, via `_wait_interrupt_reason` (`tools/workspace/worker_thread.py:3345`, read at `:3493`) |
| B `_await_reply_or_pause` | `tools/workspace/worker_runtime_process.py:1114` | 0.1 s (`DISPATCH_PAUSE_POLL_SECONDS`, `tools/workspace/worker_runtime_process.py:103`) | `self._pause_requested` (`tools/workspace/worker_runtime_process.py:1204`) + per-query pause-frame observations |
| C `_action_join` | `tools/workspace/worker_thread.py:11513` | 0.25 s, as a bare literal (`time.sleep(0.25)`, `tools/workspace/worker_thread.py:11699`) | `_SESSION_MAIN_PAUSED` (`tools/workspace/worker_thread.py:7966`), `thread.status`, `thread._stop_event`, plus the thread-local token via `_join_cancel_check` (`:11701`) |
| D `Sleep.execute` | `tools/sleep_tool.py:69` (`execute` at `:127`) | 0.1 s (`SLICE_SECONDS`, `tools/sleep_tool.py:51`) | the `_tls` bindings resolved at `tools/sleep_tool.py:161-180`, re-exported from `tools/cancellation.py` (`:55-66`) |

Four intervals, four flags, four envelope vocabularies. The proposal is not "make them agree on a
flag"; it is that there should be **one function that can be asked, by anyone, and one vocabulary
to answer in** — and that the four loops should consult that function instead of their private
flag, one loop per PR, each with a test that fails if the loop goes back.

Everything below is subordinate to one rule: **`machine_state` may not report a mode it cannot
measure.** Half of this document is therefore about what is *not* measurable today.

## 1. The contract: `machine_state(scope)`

### 1.1 Signature and return

```
machine_state(scope: str) -> {mode: Mode | None,
                              disposition: CallerDisposition,
                              reason: str}
```

`mode` is `None` exactly when the evidence needed to name a mode does not exist (section 3.3).
That is the one deliberate widening of the brief's `{mode, disposition, reason}`; the alternative
— inventing a seventh mode such as `unknown` — would put a value in the mode vocabulary that no
producer can ever assert and that callers would start branching on.

### 1.2 Scope grammar

```
session:<session_id>
worker:<name>/<instance>/<epoch>
job:<job_id>
```

Three-part worker scope, and each part earns its place:

- **name** alone is already ambiguous in this tree. `_action_join` calls `_resolve_worker_thread`
  and has to return a `_WorkerAmbiguityError` envelope when several instances of a name are live,
  whose message is *"Worker '<name>' is ambiguous: N live instances (...). Specify instance_id."*
  (`tools/workspace/worker_thread.py:1428-1430`). A state report that took a bare name would
  inherit that refusal or silently pick one.
- **instance** names the object, and the object is not the body. Under process mode the
  supervisor-side `WorkerThread` is a handle whose own thread is deliberately never started (see
  `docs/design-worker-presence.md` §2) — so "which object are you asking about" and "which body is
  doing work" are two different questions that need two different answers.
- **epoch** — the brief assumes instance ids are reused across respawns. The measurement is
  adjacent and better: a per-worker **monotonic generation** already exists for exactly this
  reason. `_allocate_generation` (`tools/workspace/worker_thread.py:7264`) allocates "a monotonic
  per-worker generation token" so that "every new `WorkerThread` instance holds a strictly higher
  generation than any thread it replaces" (`:7267-7269`), and the F2 guard uses it to reject a
  stale thread's save. **The scope's `<epoch>` should be that generation, not a new counter.** Then
  a state answer cannot be attributed to the body that has been replaced. (Whether an `instance_id`
  string is itself reused on respawn is **HYPOTHESIS** and does not matter once the epoch is the
  generation.)

### 1.3 Why `reason` is in the return value

Because `mode` is not sufficient to choose an action, and the codebase already says so twice:

- `agent/core/state.py` gives each restriction a declared severity and argues the row explicitly
  — `'pause'` carries severity 30 with the comment *"Externally paused: **wait** it out"*
  (`agent/core/state.py:68-69`), while `'timeout'` is 20 (`:67`) and `'turn'` is 40 (`:71`). Same
  observable ("blocked"), three different right answers: wait, conclude, wind down.
- `agent/core/turn_demand.py` builds `TurnDemand.reasons` as a tuple carrying **all** live
  signals (`agent/core/turn_demand.py:79-83`) precisely "so whatever announces the outcome speaks
  with one voice", and states the rule *"a stale pause must never soften a stop"*.

A caller that knows only `mode='parked'` will get the operator case and the budget case wrong in
opposite directions. `reason` is therefore not diagnostics; it is part of the routing input.

### 1.4 The name collision: `Disposition` is already taken

`agent/core/turn_demand.py:64-77` defines `Disposition` = `RESUMABLE`,
`TERMINAL_WITH_REPORT`, `TERMINAL_WITH_RECEIPT`, `DESTROYED`. That is a **turn-outcome**
vocabulary: it says how a turn ended. The brief's `disposition` (`apply-in-process` |
`forward-to-worker` | `wake` | `hold` | `return-partial` | `notify` | `refuse`) is a
**caller-routing** vocabulary: it says what the caller should do next.

They are different axes and must not share a name. Proposal:

- new enum `CallerDisposition` (7 values, section 4.1), in the machine-state module;
- `turn_demand.Disposition` **is reused, not replaced** — it is an input to `mode`/`reason`
  derivation, and `machine_state` must not restate it.

Renaming or widening `turn_demand.Disposition` is out of scope (section 7); a reader who finds two
things called disposition should find this paragraph.

## 2. The six modes

The closed vocabulary. The "measurable today?" column is the point of the table: two of the six
have no producer at all, one has only a partial one, and one is measurable only from inside the
same process.

| mode | meaning | producer that can assert it today | measurable today? | ambiguity to resolve |
|---|---|---|---|---|
| `idle` | no turn in flight and nothing live | `compose_demand(...)` returns `'running'` with empty reasons (`agent/core/turn_demand.py:85`) plus "no turn in flight"; today approximated by the worker's `_current_query_id` being unset | partly | "no turn" is not "not working": a pending inbound query or a parked caller can both look idle |
| `in-tool-call` | a tool call is executing for this scope | **none** — there is no in-flight tool-call registry anywhere in the tree | **no** | which tool, and whether the call is answering a pause (D) or ignoring it, is exactly what nothing records |
| `sleeping` | `Sleep.execute` is inside its sliced wait | `tools/cancellation.py` `_active_event`, keyed by writing thread ident (`:130-140`) | yes, **process-local only** | the key is a thread ident, so it is unusable across a process boundary and unusable after the thread ends |
| `parked` | wound down and holding, awaiting release | thread `status == 'paused'/'detached'` (`tools/workspace/worker_thread.py:11525-11526`), `_SESSION_MAIN_PAUSED` (`:7966`) | yes, but see ambiguity | `status == 'paused'` is also true while the thread is still **winding down** — the code says so at `tools/workspace/worker_thread.py:11533-11537` and reads a pause as final only on evidence (`_paused_job_report`, `:2725`) |
| `awaiting-join` | blocked on another worker's job | **none** — `_action_join` polls a registry; nothing records that the poller exists | **no** | it is a *species* of `in-tool-call`, and the only one that could name its dependency honestly |
| `terminal` | the body or the job is finished | `_TERMINAL_WORKER_STATUSES = frozenset({"killed","error","completed"})` (`tools/workspace/worker_thread.py:112`); `_JOB_TERMINAL` (`:11532`) | yes | thread-terminal and job-terminal are different facts (`"paused"` is terminal in the *registry* vocabulary but not in `_JOB_TERMINAL`, `tools/workspace/worker_thread.py:11533-11537`) |

Consequence: `sleeping`, `parked` and `terminal` are modes `machine_state` can return in PR1;
`idle` only in the weak sense above; `in-tool-call` and `awaiting-join` are **declared for
stability and refused until section 3.4 lands**.

## 3. Source precedence, and the one source that does not exist

### 3.1 The order, and why

Three sources, in descending order of evidential strength:

1. **The in-flight tool-call registry** — evidence about the *body*. ABSENT today (3.4).
2. **`compose_demand(kill=…, stop=…, timeout=…, paused=…)`** (`agent/core/turn_demand.py:85`) —
   evidence about the *authorities*. It is the composition point the module docstring claims to be
   ("the ONE composition point for the authorities that can stop a turn"), it takes the four
   authorities as explicit keyword arguments, and it already implements the rule this whole
   document depends on: the most restrictive live demand wins, and a stale pause never softens a
   stop.
3. **`AgentState.execution_state`** (`agent/core/state.py:181-187`, defaulted to
   `ExecutionState.READY` at `:210`) — the *declared* state: what the owner last asked for. A
   claim, not a measurement, and correctly the weakest of the three.

Disagreement is not an error to be smoothed over; it is the `reason`. If `execution_state` says
`PAUSED` while `compose_demand` returns `RUN` (a pause cleared by the implicit-unpause path — see
`send_query`'s implicit-unpause block, `tools/workspace/worker_thread.py:3396` ff.), the honest
answer is `mode='idle', reason='state:paused,demand:running'`, not a coin flip between the two.

### 3.2 The two ladders disagree, and both are right

`agent/core/state.py` builds a severity table where **pause (30) outranks timeout (20)**;
`compose_demand` uses precedence **kill > stop > timeout > pause**, where **timeout outranks
pause**. Merging these into one severity table would be a defect, so this design does not:

- the `agent/core/state.py` ladder arbitrates **what the agent may do**
  (`arbitrate_restriction_reasons`, `:102`, most-restrictive-wins by declared severity;
  `allowed_tools_for_rule`, `:97`). A paused agent should not be considering tools at all, so pause
  is at least as restrictive as a timeout.
- the `turn_demand` ladder answers **whether the turn continues and how it ends**. An expired
  deadline must end the turn even while a pause is live: a pause cannot extend a budget.

`mode`/`reason` are derived from **composition**, and the allowed-tools question keeps using
**severity**. `reason` names which ladder spoke.

### 3.3 What `machine_state` returns when a source is missing

Without the registry (3.1, item 1), `in-tool-call` and `awaiting-join` cannot be asserted. Two
wrong answers are available and both are common:

- report `idle` (cheap, and a lie: `idle` would mean "nothing is happening" while a 10-minute
  build is running);
- report the last mode it saw (a cache, and precisely the failure the rest of this design forbids).

The design rule, and the reason `mode` is `Optional`:

```
mode = None
disposition = CallerDisposition.REFUSE
reason = "unmeasured:in-flight-tool-call-registry"
```

`REFUSE` is in the brief's own vocabulary, so no new concept is introduced: the caller is told that
this scope needs a wait (or a decision) it cannot get from here, rather than being handed a
plausible mode. A caller that receives `REFUSE` for a scope it must act on has one honest option —
return or refuse to its own caller (section 4.3).

### 3.4 The follow-up slice that makes the other two modes real

**The in-flight tool-call registry** — a slice of its own, not part of PR1:

- keyed by the same scope string as section 1.2 (`session:` / `worker:` / `job:`), written where a
  tool call starts and cleared where it ends — including on the pause path, or the registry becomes
  a second source of stale `paused` records;
- it must record *what* the call is, because `awaiting-join` is only distinguishable from a
  generic `in-tool-call` if the join says so;
- its acceptance test is not "the entry exists after the call": it is **an entry is observable
  while the call is still running**. The only way to write that test honestly is a probe *third*
  party — the caller is blocked inside the call, so a caller-side assertion is a tautology
  (**HYPOTHESIS**: the shape of that probe; the constraint is measured, the test design is not).

Until it lands, the answer is `REFUSE` (3.3), and section 4.2's `in-tool-call` and `awaiting-join`
rows are the *routing design*, not behaviour anyone can observe yet.

## 4. Disposition: the routing table

### 4.1 `CallerDisposition`

`APPLY_IN_PROCESS`, `FORWARD_TO_WORKER`, `WAKE`, `HOLD`, `RETURN_PARTIAL`, `NOTIFY`, `REFUSE`.
Distinct from `turn_demand.Disposition` (1.4). Every value answers "what should the caller do",
never "how did this end".

### 4.2 mode × scope-kind

| mode | `session:<id>` | `worker:<n>/<i>/<e>` | `job:<id>` |
|---|---|---|---|
| `idle` | `APPLY_IN_PROCESS` | `FORWARD_TO_WORKER` | `REFUSE` |
| `in-tool-call` *(unmeasurable in PR1)* | `APPLY_IN_PROCESS` | `FORWARD_TO_WORKER` | `HOLD` |
| `sleeping` | `WAKE` | `FORWARD_TO_WORKER` | `HOLD` |
| `parked` | `APPLY_IN_PROCESS` | `WAKE` | `HOLD` |
| `awaiting-join` *(unmeasurable in PR1)* | `RETURN_PARTIAL` | `NOTIFY` | `RETURN_PARTIAL` |
| `terminal` | `REFUSE` | `REFUSE` | `NOTIFY` |
| *any, unmeasured* | `REFUSE` | `REFUSE` | `REFUSE` |

Why each row:

- **`idle`** — the owner's controller can act on an idle session in place; a worker's body may live
  in another interpreter (process mode is the production case per `docs/design-worker-presence.md`
  §2), so a verb must be forwarded, never executed locally; a job is a *record*, not a body, so
  there is nothing to apply to it.
- **`in-tool-call`** — same two, plus: a job in flight has no verb that shortens it, so the caller
  waits. (The pause must reach the tool thread — that is what `tools/cancellation.py`'s
  thread-ident-keyed registry exists for, `:130-140`.)
- **`sleeping`** — the only mode whose wait is *already* sliced at 0.1 s
  (`tools/sleep_tool.py:51`) and whose interrupt is a shared `Event` (the module docstring at
  `tools/sleep_tool.py:11-20` says the pause travels via `bind_pause_event` as the same `Event` the
  controller owns), so waking it is a real verb with a bounded latency rather than a hope.
- **`parked`** — on a session, resume is the owner's own state write
  (`clear_restriction('pause')`, as `send_query` does for the implicit-unpause path); on a worker it
  is a wake through the pause/resume events; on a job it stays pending, which is what
  `_action_join` already reports (`status='paused'`, note "job remains pending").
- **`awaiting-join`** — the join already reports the *caller's* answer (`status='paused'`,
  `tools/workspace/worker_thread.py:11525`), so the session cell is `RETURN_PARTIAL`: do not keep a
  caller blocked on a chain of waits.
- **`terminal`** — nothing left to apply; a job still has a receipt/report worth announcing, which
  is `NOTIFY`.

### 4.3 Two rules

**R1 — a caller that cannot act must return or refuse, never silently degrade into polling.**
This is not new policy; two loops already obey it locally, which is the evidence that it is the
house rule and not an invention:

- `send_query` returns an `interrupted` envelope within one slice instead of blocking out its
  timeout (`tools/workspace/worker_thread.py:3475-3495`; the envelope is built by
  `_interrupted_reply`, `:3374`);
- `_action_join` returns `status='interrupted'` **without cancelling the job**
  (`tools/workspace/worker_thread.py:11527-11530`), because its caller's turn is gone and the wait
  is pointless.

The failure mode R1 forbids is the one audit D16 recorded: an unsliced wait turned a pause into a
"timeout", the one verdict whose answer is *kill the worker*
(`tools/workspace/worker_runtime_process.py:1124-1136` makes the same argument for the dispatch
side).

**R2 — disposition is derived per call; no cached snapshot outlives the moment it was true.**
A stored `mode` is a stale-pause generator: the very thing `compose_demand` was written to prevent
("a stale pause must never soften a stop"). Cheap derivation, no memoisation, no state on the
answer object.

## 5. The four loops — four independently merged slices

Each row is its own PR. Table first, notes after.

| # | loop | slice | reads today | would ask | pinning test today | risk if merged alone |
|---|---|---|---|---|---|---|
| B | `tools/workspace/worker_runtime_process.py:1114` `_await_reply_or_pause` (called from `dispatch_query`, `:998` → `:1031`) | 0.1 s (`DISPATCH_PAUSE_POLL_SECONDS`, `tools/workspace/worker_runtime_process.py:103`) | `self._pause_requested.is_set()` (`tools/workspace/worker_runtime_process.py:1204`); `self._pause_observations[qid]`; policy `PAUSE_WHILE_IN_FLIGHT_QUERY` read once (`:1152`, value `PAUSE_HOLD` at `:121`) | `machine_state(worker_scope)` for the `HOLD`/`RETURN_PARTIAL` decision | **yes** — `tests/test_pause_in_flight_policy.py` pins the single read site (`:1150-1151`) and both behaviours (`:1119-1120`) | none material: it already has one authority read site and a pinning test; this is why it goes first |
| A | `tools/workspace/worker_thread.py:3396` `send_query` | 0.5 s (`QUERY_WAIT_SLICE_SECONDS`, `tools/workspace/worker_thread.py:119`) | the caller's TLS bindings via `_wait_interrupt_reason` (`tools/workspace/worker_thread.py:3345`, called `:3493`) — already the public seam (`tools/sleep_tool` re-exports `is_interrupted`/`cancel_reason`); **and** `self._agent.state.restriction_reason`, `self._manual_only_pause` for the implicit-unpause write | `machine_state(session_scope)` for the envelope's `reason` | no | the implicit-unpause block is a **write** (`leave_reading_mode('pause')`, `_pause_event.clear()`, `_resume_event.set()`); `machine_state` must never be the thing that performs it, or a read becomes a resume |
| C | `tools/workspace/worker_thread.py:11513` `_action_join` | 0.25 s, bare literal `time.sleep(0.25)` (`tools/workspace/worker_thread.py:11699`) — **no named constant** | `_SESSION_MAIN_PAUSED` (`tools/workspace/worker_thread.py:7966`, a module-level `set`), `thread.status`, `thread._stop_event`, `thread.is_alive()`, plus `_join_cancel_check()` (`:11701`) → `is_interrupted`/`cancel_reason` | `machine_state(job_scope)` for the early-return row (4.2) | partly | it is the only loop with a **second authority** for a fact `compose_demand` also composes; divergence here is the stale-pause/softened-stop class. The literal must become a constant *in the same slice* or the slice cannot be pinned |
| D | `tools/sleep_tool.py:69` (`execute` `:127`) | 0.1 s (`SLICE_SECONDS`, `tools/sleep_tool.py:51`) | `_tls` bindings resolved at `tools/sleep_tool.py:161-180`; `_external_stop` (`:110`, `agent_config['stop_check']`, normally absent — stripped by `agent/config/models.py:14-15`) | `machine_state(session_scope)` for `reason=='paused'` (`tools/sleep_tool.py:188-194`) | no | it is also the **writer** half of `tools/cancellation.py`'s registry, so changing its read path changes what the partial block on the dispatch thread sees (`:130-140`) |

Order **B → A → C → D**: start where a pinning test already exists (B), then the loop with a named
slice constant and a clean envelope (A), then the loop that needs a constant extracted first (C),
then the loop that is simultaneously a writer for another loop's evidence (D).

Notes per row, one line each:

- **B** — already good enough to be the worked example: one policy constant, one read site, both
  behaviours pinned. Its only dishonesty is that under `PAUSE_HOLD` a live pause is invisible to
  the caller for the whole wait (`tools/workspace/worker_runtime_process.py:1131-1134`), so
  `machine_state` would say `parked` while the caller still blocks. Fix by passing the observed
  pause into the envelope's `reason`, not by changing the policy.
- **A** — the loop is correct and the fix is *replacement of the read*, not of the wait. Keep the
  write.
- **C** — four private reads should become one call. `_SESSION_MAIN_PAUSED` is a module global, not
  a per-session authority; that is the divergence risk, and it is why C is the slice most likely to
  produce a *behaviour* change rather than a refactor.
- **D** — `reason=='paused'` is the one place a caller-facing envelope already distinguishes pause
  from stop; it stays, and its input moves to `machine_state`.

## 6. The contract test (its own section, because it is the whole argument)

One test **per slice**, one shared body, parameterised by `(loop_name, slice_seconds, drive_pause,
read_envelope)`. Four tests that differ only in plumbing; if they diverge in substance, the
contract is not a contract.

```python
# tests/test_machine_state_contract.py
#
# The contract: a loop that is waiting must learn about a pause from the AUTHORITY,
# within one poll slice, through a route that writes NO command file.
#
# Mutation target: replace the loop's `machine_state(...)` consult with its private
# flag read (e.g. `self._pause_requested.is_set()` for B,
# `thread.status == 'paused'` for C). This test MUST go red. If it stays green, the
# test is measuring the old flag, not the new authority.

@pytest.mark.parametrize("loop", ["dispatch_query", "send_query", "action_join", "sleep"], indirect=True)
def test_pause_reaches_a_blocked_waiter_without_a_command_file(loop):
    # 1. Get the loop blocked in its wait.
    started = time.monotonic()
    waiter = loop.start_blocked_wait()          # background thread: the CALLER

    # 2. Raise the pause through a route that cannot write a command file.
    #    This is the same in-process authority the controller uses; it touches the
    #    pause event / park flag and nothing else.
    assert not loop.command_dir_has_files()      # nothing was queued
    loop.pause_via_authority()
    assert not loop.command_dir_has_files()      # the pause wrote no file

    # 3. The waiter notices within ONE slice.
    envelope = waiter.result(timeout=5 * loop.slice_seconds)
    elapsed = time.monotonic() - started
    assert elapsed <= 2 * loop.slice_seconds                       # one slice, plus scheduling
    assert envelope["reason"] in ("paused", "turn_cancelled")       # a pause, not a timeout
    assert envelope["reason"] != "timeout"

    # 4. Nothing was destroyed to satisfy the wait.
    assert loop.job_still_registered()           # for C: the job is NOT cancelled
```

Why the *no command file* clause is load-bearing: this tree **has** a command channel, and it is
file-based — `command_channel`'s own docstring spells out the claim/`os.replace` protocol and the
quarantine-on-refusal rule (`tools/workspace/worker_thread.py:5072-5083`). A test that raises a
pause by writing `command.json` proves only that the loop reads a **file**. The claim in this
design is different and stronger: the loop consults the **authority**. With no file written, the
only route by which step 3 can happen is the loop asking `machine_state` (or, before the slice
lands, asking the flag it is being migrated off — which is what the header's mutation catches).
Drop the clause and the test passes for a loop that never learned anything, which is exactly the
shape of D16.

Second assertion worth stating explicitly, since it is the one people delete: `elapsed <= 2 *
slice_seconds`. The four intervals are 0.1/0.5/0.25/0.1 s (section 0) and each exists *for this
bound* — `QUERY_WAIT_SLICE_SECONDS`'s comment says so in as many words
(`tools/workspace/worker_thread.py:114-118`), and `SLICE_SECONDS`'s comment says the loop "never
blocks longer than one slice without re-checking the interrupt" (`tools/sleep_tool.py:49-50`).

## 7. Non-scope for PR1

1. **No storage unification.** The journal, the command channel
   (`tools/workspace/worker_thread.py:5072-5083`) and the session store stay three separate stores.
   Machine state is *derived*, never a fourth store; a cache would violate R2 (4.3).
2. **No tool-call registry** (that is 3.4). PR1 must ship with `mode=None`/`REFUSE` where that
   source is required, and a test that pins the refusal, so the gap is visible rather than papered
   over.
3. **No routing rows for `config_changed` / `permission_changed`.** **HYPOTHESIS**: these feel like
   waits that should also consult the authority, but no wait in this tree has been shown to re-read
   config or permissions mid-wait, and inventing a row would be inventing a waiter. The measurement
   that would settle each: grep the four loops plus `ToolBase` for a mid-wait re-read of
   `agent_config`/permission state, and count *one* observed wait whose outcome changed because a
   permission changed underneath it. Until then, out.
4. **No change to `turn_demand.Disposition`** and no second enum called `Disposition` (1.4).
5. **No `machine_state` write path.** It derives; it does not resume, release, wake or clear
   (5, note A).

## 8. Migration, rollback, and the production signal that a slice is wrong

Each slice is additive on the read side and revertable without touching the other three: the loop
keeps its structure, loses one flag *read*, gains one call. The flag itself is deleted in the slice
— that is the point — so rollback is `git revert`, which restores it. The constraint that keeps
slices independent: **no slice may delete a flag another slice's loop still reads**; the four flags
in section 0 are disjoint, which is why the ordering works.

| slice | removes (reads) | rollback | production signal that this slice is wrong |
|---|---|---|---|
| B `_await_reply_or_pause` | `self._pause_requested` (`tools/workspace/worker_runtime_process.py:1204`) → `machine_state(worker)` | revert; `PAUSE_WHILE_IN_FLIGHT_QUERY` and its one read site are untouched, so revert is total | a caller's envelope says `timeout` for a turn that was paused — the exact D16 sentence reappearing after B |
| A `send_query` | the TLS read at `tools/workspace/worker_thread.py:3493` (replaced by a `machine_state(session)` call that returns the same reason) | revert; the loop's slice arithmetic (`:3482`) is untouched | a pause-to-envelope latency above ~1 s in the caller's timestamps (bound is one 0.5 s slice), or any `leave_reading_mode` firing on a path that only read state |
| C `_action_join` | `_SESSION_MAIN_PAUSED`, `thread.status`, `thread._stop_event` → one `machine_state(job)`; and the `0.25` literal (`tools/workspace/worker_thread.py:11699`) becomes a constant | revert; the registry and budget logic are untouched | a join returning `timeout` while the session is paused, or a **stop softened by a pause** (the `turn_demand` rule) — i.e. a job that keeps waiting after its worker was killed (the `_stop_event` read in the join poll loop today) |
| D `Sleep.execute` | the `_tls` pause read at `tools/sleep_tool.py:161-180` → `machine_state(session)` for the `reason` | revert; `bind_pause_event` (`tools/cancellation.py`) keeps writing, so the partial block still sees the registry entry | a `Sleep` returning `reason='paused'` while `machine_state` says `running` — that divergence is *already* possible today (D reads the TLS, nothing else reads the same fact) and D is only worth landing if it closes it |

Cross-slice signal (any slice): a `mode` that never changes across two consecutive calls to the
same live scope, or `mode=None` on a scope the operator is watching. Both mean a source died and
the refusal is doing its job — the fix is the source, never the refusal.
