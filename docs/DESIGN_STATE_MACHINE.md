# Design · The state machine (turn, tool, worker)

Status: reference model. Authored 2026-11-21 against `dev@dc4f09e5`, branch `docs/design-state-machine`.

Roots: every factual row in this document carries `file:line` or the word UNMEASURED. A row that
cannot name its root is a rumour and is labelled as one. Line numbers were re-derived for this
document, not copied from another agent's table; two claims in the dispatch that prompted it were
wrong and are corrected in §9.4.

Scope: how a state change -- pause, stop, timeout, budget, kill -- reaches a tool that is already
running, and how the tool gets out while telling the truth about what it did. Not in scope: C132
(mid-turn typed text is delivered a full turn late -- a separate defect, a separate document) and
not the UI yellow bar.

What this document is: an account of the machine that exists, the machine that is missing, and what
"done" means for each missing piece. It is not a proposal for a configuration format. Reactions to
state are branches in code, because a table of behaviours kept in JSON is a control that can be
edited into a control that cannot do its job.

## 1. The shape -- state is read at the moment of dependence, never carried

The model is one sentence: a state change does not interrupt a tool, it becomes visible to a tool
that is already looking.

So a tool is one of two kinds, and the kind is a property of the tool, not of the situation:

A quick tool does one thing and returns. It reads no state, holds no loop, and is atomic from the
model's point of view. Most tools are quick. They are not the problem and they must not be given a
loop -- a loop in a tool that takes 50 ms is a way to make an agent wait 50 ms per state read for
nothing.

A long tool owns a polling loop. It is the only party that knows where its own safe escape points
are -- between two shell commands, between two API pages, at the top of a slice -- so it, and only
it, decides when the loop gets to notice the world.

    def run_long(step, is_done, read_state):
        started = now()
        while True:
            state = read_state()            # measured here, not remembered
            if state is RUNNING:
                step()
                if is_done():
                    return Result(ok=True, partial=False)
            else:
                return Result(ok=False, partial=True,
                              reason=state.name,   # why we stopped
                              elapsed=now() - started,
                              note=state.tool_note)  # what we did NOT do
            sleep(SLICE)

Three rules make that skeleton honest.

The escape returns data, it never raises. An exception says "this failed"; an interrupted long tool
has not failed, it has stopped early with a truthful partial result. Raising would push the decision
upward to code that knows less than the tool does.

The escape never claims success. `ok=False`, `partial=True`, `reason=<state>`. The caller must be
able to tell a complete result from a truncated one without guessing.

The loop reads state and only state. It does not cache the last state, does not receive state as an
argument that was captured at entry, and does not consult a ledger. This is the same discipline the
authority reconciler applies to permissions: no snapshot of authority outlives the moment it was
true.

Long tools that already have this shape, measured:

| Tool | Loop | Slice | Escape behaviour | Root |
|---|---|---|---|---|
| Worker dispatch | `while True` run loop, per-query wait | `QUERY_WAIT_SLICE_SECONDS = 0.5` | `interrupt_reason = self._wait_interrupt_reason()` -> `_interrupted_reply(...)` | `worker_thread.py:117`, `:5411-5419`, `:3072`, `:3079`, `:3090-3092` |
| Container exec | `while thread.is_alive(): thread.join(min(_WAIT_SLICE_SECONDS, remaining))` | `_WAIT_SLICE_SECONDS` | returns `_interrupted_payload(...)`: `status="interrupted"`, `exit_code=None`, empty stdout/stderr, `note` states the process inside the container was NOT killed | `infra/container_manager.py:2677`, `:2703-2717`, `:2721-2726`, `:2733` |
| LLM stream (agent turn) | `for stream_event in _iter_stream_events(...)` with an exit latch | event-driven | `compose_demand(...)` -> `if demand is STOP: halted = True; break` | `agent.py:1930-1932` latch, loop `:1936`, decision `:1952-1963` |
| Sleep | slice loop capped at `MAX_SECONDS = 300.0` | `SLICE_SECONDS = 0.1` | returns after the slice budget | `tools/sleep_tool.py:47`, `:51`, `:69` |

Everything else: quick.

The ceiling to name out loud: for container exec, escaping the loop is not killing the work. The
process inside keeps running and the escapee cannot see it. An interrupted exec therefore has to be
paired with either a kill or a re-attach, and today it is paired with neither -- which is exactly the
"stopped mid-journey" failure the audit already names (`docs/audit-pause-stop-timeout.md:714`).

## 2. Six sources, one answer

There are six things that can stop a turn. They are not six predicates to be consulted in six places
by six callers: a tool asks one question and gets one answer.

    kill          the worker is being torn down
    stop          the user pressed stop; the turn must end, deliverable in hand
    timeout       the turn's wall clock is spent
    token_budget  the turn's token allowance is spent
    turn_budget   the session's turn allowance is spent
    paused        the user paused; work resumes, nothing is torn down

The composition point exists and is correct: `compose_demand(*, kill, stop, timeout, token_budget,
turn_budget, paused) -> TurnDemand`, `agent/core/turn_demand.py:78-103`, with documented precedence
kill > stop > timeout > token_budget > turn_budget > paused. That is the API this document is about;
`TurnState.current()` in the dispatch is the same idea under a different name, and the name we should
use is the one that exists.

The measured defect is not that the sources are separate. It is that the composition function is
called from exactly one place, `agent.py:1952`, and that call supplies two of the six:

    stream_demand = compose_demand(stop=self.should_halt(), paused=self.should_pause_stream())

`timeout`, `token_budget`, `turn_budget` and `kill` are parameters nobody supplies. The machinery for
composing six sources is present and starved; four of its inputs are decorative on this path. That is
a much cheaper fix than inventing a composition layer, and it is the first thing §9 puts on the list.

The predicates behind the two supplied inputs, for the record: `should_halt()` at `agent.py:695-712`
reads a callback (`self.halt_check()`) rather than reading state, and `should_pause_stream()` at
`:714-734` compares epochs (`self._pause_epoch != self._turn_pause_epoch`) so that a pause taken
mid-turn is visible inside the turn.

One more thing has to be said, because it is the reason this document is being written rather than a
code change. There is a second, older answer to "what is the state of this turn": `execution_state`
(`agent/core/state.py:200`, written through `set_execution_state`, `:500`), alongside
`class TurnState(enum.Enum)` at `state.py:165`. Two answers to one question is the F1 failure mode in
miniature: whatever the user is shown is derived from one of them, and the tools read the other. Two
sources of truth about state cannot both be right, and the fix is a single reader over the six, with
`execution_state` becoming a projection of it rather than a parallel fact.

## 3. Reactions -- branches in code, one row per demand

Each long tool reacts to the answer, and the reaction is a branch on the enum. Not a table loaded
from config, not a per-tool preference file: the reaction is behaviour, and behaviour that can be
edited from outside is behaviour that can be made to lie.

| Demand | The tool | The agent | The report |
|---|---|---|---|
| RUNNING | do the next slice, check done, sleep | keep streaming | nothing yet |
| PAUSE | escape at the slice boundary, return partial, `reason="paused"` | enter forced-report mode: only `Respond` is permitted; the notice goes into the CURRENT turn | the turn ends with a written report |
| STOP | escape at the slice boundary, return partial, `reason="stop"` | do not deliver; drop the report onto the message stack (§7) | collected later, not lost |
| TIMEOUT | escape, return partial with `elapsed` | same as STOP, but the report is owed to the user in-turn if possible | report or stack |
| TOKEN_BUDGET | escape, return partial, `reason="token_budget"` | same as TIMEOUT | report or stack |
| TURN_BUDGET | escape before starting another slice | same as TIMEOUT | report or stack |
| KILL | escape with whatever is in hand; no guarantee it is delivered | nothing; this path is allowed to lose the report | nothing owed |

The forcing mechanism for PAUSE is already half-built, which is why the first slice is cheap:

- the allow-list is computed by `AgentState.get_allowed_tools()` (`state.py:637`), `allowed_tools_for_rule`
  (`:87`), described by `describe_allowed_tools` (`:143`);
- it is enforced in `agent/core/tool_executor.py:386` (`and tool_name in
  allowed_tools_for_rule(restriction_rule('pause'))`) and `:696` (`is_tool_allowed`);
- it is switched on by `agent.py:1436` (`enter_reading_mode`) and `agent.py:1519`
  (`_apply_pause_reading_mode`), called at `:2191`.

What is not built is the delivery of the coercion into the turn that is currently running: whether the
notice lands in the current turn or waits for the next turn boundary is UNMEASURED. That single
measurement decides whether slice 1 is a fix or a rewrite, and it has to be taken before any code is
written.

## 4. Pause, walked through

1. The user pauses. The session records the intent; the pause epoch advances.
2. A long tool's next `read_state()` notices. It does not need to be told -- nobody interrupts it. It
   escapes at its own slice boundary and returns a partial labelled `paused`.
3. The agent's stream loop is already latched on the same demand (`agent.py:1936`, `:1952`), so the
   turn stops generating tool calls.
4. The allow-list narrows to `Respond`. `tool_executor` refuses everything else with a named refusal
   (`tool_executor.py:386`). A skip is not a pass and a silent no-op is not a refusal: from here on,
   the only way to make progress is to write.
5. The agent writes its report and calls `Respond`. That call is the only legal exit from the turn.
6. The turn ends paused. Nothing is torn down. The next message resumes from here.

Two known holes in that walk, both measured, both out of scope for slice 1 but named so nobody
discovers them for the first time in production: whether step 4's notice is visible in the current
turn (UNMEASURED), and the fact that `AgentController.continue_session` calls `self.resume()`
unconditionally (`web_ui/backend/bridge.py:404`), which clears the pause event (`:615`), leaves
reading mode (`:621-623`) and flips PAUSED to RUNNING (`:657-658`). A queued message therefore
cancels a pause rather than waiting behind it. That is C132 territory.

## 5. Stop, walked through -- including the hard detach

A stop is not a pause with a shorter fuse. A pause promises resumption; a stop promises an end and
owes the user whatever had been produced.

1. Stop is requested. `should_halt()` (`agent.py:695-712`) starts returning true -- note that it reads
   a callback, so the source of truth for stop is currently a function pointer rather than state.
2. Every long tool escapes at its next boundary. The agent stream loop breaks with `halted = True`
   (`agent.py:1952-1963`).
3. The agent is asked for the report it has. If it can still call `Respond`, the report is delivered
   in-turn and the story ends here.
4. If it cannot -- the turn is being torn down, the transport is gone, the user closed the tab -- the
   report goes onto the message stack (§7) instead of into a socket that no longer exists.
5. On the next turn for that session, the stack is drained and the orphaned report is handed over.

Step 4 is the hard detach, and it does not exist today. Measured: the claimed detach site
`worker_thread.py:3422-3425` is inside `pause()` (after `wlm.pause()` at `:3417`, it does
`_park_event.set()` and `_resume_event.clear()`), not a stop path. Nothing collects a detached
worker's final `Respond`; the audit already names it as a gap with no correlation and no drain
(`docs/audit-pause-stop-timeout.md:714`, `docs/DESIGN_TURN_LIFECYCLE.md:177`).

## 6. Timeout, walked through

1. A wall clock for the turn is spent. Today the value exists as a parameter of the composition
   function (`agent/core/turn_demand.py:78-103`) and is not supplied by the only caller -- the read
   sites for the clock are UNMEASURED.
2. Same escape, same partial, `reason="timeout"`. The difference from PAUSE is only what happens
   next: a timeout does not invite the user back, so the report must leave now or go on the stack.
3. The report is written with the elapsed time and the point of truncation, because the difference
   between "this is the answer" and "this is where I ran out" is the whole value of the message.

Token budget and turn budget are the same walk with a different clock. That is the argument for one
composition point rather than five: five walks that differ only in a label are five chances to
diverge.

## 7. The message stack (mailbox) -- design only, not implemented

The problem the stack solves: a worker (or the main agent) finishes work at a moment when nobody is
listening -- stopped, detached, tab closed, session rotated -- and its final `Respond` has nowhere to
go. Today it is dropped, and the user is left with a worker that "stopped mid-journey".

The shape:

- One append-only stack per session, keyed to the worker instance that produced the entry. Append is
  cheap and needs no reader.
- An entry is `{seq, at, worker_instance, session_id, kind, status, content}`. `kind` distinguishes a
  final report from a system notice; `status` records how the producing turn ended (ok, stopped,
  timeout, paused, killed) because the reader must not have to infer it.
- Drain happens at TURN START, derived from the stack, never pushed into a socket. This is the same
  discipline as §8: a push that can be missed is a drop with extra steps.
- Delivery is at-least-once with a read cursor per consumer. The cursor is advanced only after the
  entry has been rendered into the conversation, not when it is dequeued -- otherwise a crash between
  the two loses the report.
- A killed worker's entry is best-effort and marked as such. KILL is the one demand (§3) allowed to
  lose the report, and the stack must not pretend otherwise.

Measured status of the idea: `mailbox|inbox|pending_report|unread_report|message_stack` has **zero**
Python hits in `agent/`, `tools/`, `web_ui/backend/`. The only "mailbox" in the tree is a
config-update pattern (`agent.py:756`, `web_ui/backend/controller/__init__.py:182`, `:515`,
`worker_runtime_main.py:556`, `addendum_routes.py:403`) and it carries configuration payloads, not
reports. `tools/workspace/job_registry.py` exists and is the nearest existing structure; its record
fields are UNMEASURED. Building the stack on the job registry rather than beside it is the obvious
first question for the implementing slice.

## 8. Context injection -- state changes must be in history, derived, not pushed

If a state change happens and the model cannot see it, the model will keep behaving as though it had
not happened: it will call another tool, or apologise for a pause it was never told about. So every
state change has to land in two places -- the ledger, and the LLM's own history.

The rule that makes it reliable is the same one as §7: the injection is DERIVED at the start of the
turn from the state, not pushed into the stream at the moment of the event. A push can arrive late,
can arrive twice, or can arrive after the thing it describes has already been superseded by a third
change. Derivation at turn start is idempotent: the same state produces the same sentence, whatever
happened in between.

The corollary that matters for honesty: injection must not be able to fail silently. Today the pause
machinery injects through paths at `agent.py:1497-1532` and `web_ui/backend/bridge.py:3457-3477`
(`inject_system_notice`), and whether those return a count or drop quietly is UNMEASURED. The moment
it is measured, the answer has to be a return value that the caller is obliged to check -- a control
that cannot do its job must refuse, not degrade into a different control.

## 9. Honest map -- what is in the code, what is not, what is next

### 9.1 In the code and working

| Piece | Root |
|---|---|
| Six-source composition with documented precedence | `agent/core/turn_demand.py:78-103` |
| Pause predicate that is visible inside a turn (epoch compare) | `agent.py:714-734` |
| Stream loop that honours a composed demand and can break | `agent.py:1930-1932`, `:1936`, `:1952-1963` |
| Allow-list narrowing to `Respond`, enforced with a named refusal | `state.py:637`, `:87`, `:143`; `tool_executor.py:386`, `:696` |
| Polling loop with slice escape, three independent instances | `worker_thread.py:117`/`:5411-5419`; `container_manager.py:2677`/`:2721-2726`; `sleep_tool.py:69` |
| Interrupted exec is labelled, not faked as success | `container_manager.py:2703-2717` |

### 9.2 Partly there

| Piece | What exists | What is missing | Root |
|---|---|---|---|
| Composition | the function, six parameters, documented precedence | three of six parameters are never supplied by the only caller (`timeout` was wired by `b642db8f` - see 9.6) | `turn_demand.py:78-103`; `agent.py:2035-2039` |
| Forced-Respond on pause | allow-list, enforcement, `enter_reading_mode` | whether the coercion lands in the CURRENT turn | `agent.py:1436`, `:1519`, `:2191`; injection timing UNMEASURED |
| Stop | halt predicate, loop break | a collection path for a report produced during teardown | `agent.py:695-712`, `:1952-1963` |
| State as one answer | `TurnState`, `execution_state`, `set_execution_state` | one reader over the six; today two parallel answers exist | `state.py:165`, `:200`, `:500` |

### 9.3 Absent

| Piece | Evidence |
|---|---|
| Message stack / mailbox for orphaned reports | zero Python hits for `mailbox|inbox|pending_report|unread_report|message_stack` |
| Any collector for a detached worker's final `Respond` | the claimed site `worker_thread.py:3422-3425` is inside `pause()`; audit names the gap at `docs/audit-pause-stop-timeout.md:714` |
| A `TurnState.current()` / unified state reader | no `current_state(` or `.current()` found on this path (UNMEASURED: a repo-wide second pass would be needed to say "nowhere") |
| This document | `docs/DESIGN_AUTHORITY_RECONCILER.md`, `DESIGN_TURN_LIFECYCLE.md`, `DESIGN_RESOURCES.md` exist; `DESIGN_STATE_MACHINE.md` did not |

### 9.4 Corrections to the dispatch that prompted this document

Two claims in the handed table were wrong, and both were wrong in a way that would have sent the
implementing slice to the wrong file:

- the agent stream loop is at `agent.py:1936` (latch `:1930-1932`), not `~:1883`;
- `worker_thread.py:3422-3425` is inside `pause()` (`_park_event.set()`, `_resume_event.clear()`),
  not a stop/detach path. There is no stop/detach path to find.

And one claim was wrong in the opposite direction, in our favour: the six state sources are not six
separate predicates that fail to compose. The composition function exists and is correct; it is
starved of inputs. That changes the first slice from "build a composition layer" to "supply four
arguments and prove each one is read at the moment of dependence".

### 9.5 Next, in order

1. Supply the three inputs still missing at the seam (`agent.py:2035-2039`) -- token budget, turn
   budget, kill -- each behind its own measured predicate and its own red test. `timeout` is DONE (9.6); a
   green on one input says nothing about the others.
2. Measure the pause injection timing (`agent.py:1436-1600`, `:1497-1532`,
   `bridge.py:3457-3477`) before writing the coercion. This single measurement decides the slice.
3. Slice 1: pause on a worker forces a `Respond` in the current turn; the report flows back and the
   main agent halts with it. Red test first, then mutation proof -- the fix is only verified when the
   original failing case is re-run through the channel that failed.
4. Message stack (§7), built on or alongside `tools/workspace/job_registry.py`, drained at turn
   start. Design is in this document; implementation is a later round.
5. Fold `execution_state` into the single reader so there is one answer to "what is the state".

UNMEASURED, carried forward explicitly rather than guessed: read sites for `token_budget`,
`turn_budget`, `kill`; pause injection timing; `inject_system_notice` return count and silent-drop
path; `job_registry` record fields.

---

### 9.6 `timeout` is wired - and it was a decision, not a wiring task

Recorded 2026-12-02, after `fix/halt-path-invariants` merged (`b642db8f`). It supersedes exactly one row of 9.2 and one item of 9.5; everything else in this document still stands.

- **What was wired.** The seam now composes `compose_demand(stop=..., timeout=..., paused=...)` (`agent/core/agent.py:2035-2039`) from a new predicate `should_timeout_stream()` (`:744-766`), True only when `restriction_reason == 'timeout'` **and** `restrictions_active`. The second half is load-bearing: `restrict()` can set a reason without raising the flag, so the predicate refuses to read a reason as a halt on its own. It is a pure read - no clock, no mutation, nothing consumed - so polling it per stream event cannot itself expire a turn.
- **Why the naive version was red.** Wiring all four inputs at once produced 8 failures in a 44-file band, 0 pre-existing (measured Gen 73). The break site then inspected only `demand is Demand.STOP` and discarded `disposition`, so seven turns disposed `TERMINAL_WITH_REPORT` ended as a bare `interrupted` with no report. Three commits had to land before the wiring was honest: `disposition` became the first reader that vocabulary ever had, the halt committed its wire `tool_calls` with "never ran" results, and the stop sentence became reason-aware. **Wiring one input is a semantics change; treat each remaining input the same way, not as plumbing.**
- **The latch and the grace turn.** A real timer stays CRITICAL, so the restriction is still in force after the halt; the one report generation the disposition owes would therefore re-halt on its own first event and produce an EMPTY report. The granted report turn is exempt from the timeout predicate, scoped by the loop-local `report_turn` (`agent.py:1814-1827`) and recomputed every iteration, so the timeout is enforced again from the very next turn. `stop` is deliberately not exempt (a user stop is absolute) and `paused` is not exempt (it has its own epoch mechanism).
- **The other three inputs are not plumbing either**, and the operator's rulings already fix their shape: the **token ceiling** is compaction (Respond + `SummarizeTool` + the write hatch), never a halt; the **turn budget** narrows the allow-list and needs no sentinel because `for turn in range(max_turns)` is 0-based and runs exactly `max_turns` turns - the range is the guarantee, and there is no `turn >= max_turns` comparison in that loop; **kill** has no session-level predicate at all (only worker-scoped `WorkerThread.kill()`), so it must not be wired until one exists.
- Proof carried: `tests/test_halt_path_invariants.py` pins the halt, the single report-turn grant, the predicate's six-case table and a still-active-timeout report turn that must be non-empty. Reverting the exemption reddens it with `assert 2 == 1` on the count of `interrupted`.
