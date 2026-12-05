# Design: the nervous system - one envelope, four fates, one routing table

Status: spec. No code in this file. Every load-bearing claim carries a root: `DISK:path:line`
(a line on disk), `REF:sha` (a merged commit) or `TOOL:name` (an instrument that can re-run it).
A claim without a root is written as HYPOTHESIS and carries an expiry.

Epistemic tags used below. Formalising them into a KB primitive is a separate doc (deferred):
FACT = measured with a root. INTENT = operator ruling, dated. HYPOTHESIS = unverified.
CONTRACT = has an executing gate (a test, a census, a mutation receipt).

## 1. What is wrong today

### 1.1 Seven paths, five vocabularies (FACT)

A signal can reach an agent or worker by seven independent routes, and delivery outcomes are
spelled five different ways.

| path | transport | addressing key | fate vocabulary | root |
|---|---|---|---|---|
| fenced command channel | file (`command.json`), atomic claim | one worker incarnation (session/worker/instance/**epoch** fence) | obeyed / quarantined / discarded-as-superseded | `DISK:tools/workspace/command_channel.py:182,241,279,295`; drained at `DISK:tools/workspace/worker_thread.py:4336` |
| notice delivery | in-process queue + ledger | a **session** (appended to its transcript) | delivered / queued / refused (+ dropped after 3 attempts) | `DISK:tools/workspace/notice_delivery.py:79,174,291,412` |
| job registry | in-process registry | a job id | completed / paused / timeout / error / stopped / interrupted | `DISK:tools/workspace/job_registry.py:183`; `DISK:agent/config/defaults.py:114` |
| control-plane ledger | JSONL append, per day | workspace | applied / refused / queued / delivered / no-live-instance (per call) | `DISK:agent/control_ledger.py` |
| control frames | runtime protocol frame | one live child process | ack / no ack | `DISK:tools/workspace/worker_runtime_process.py:1199` |
| bridge events | in-process `threading.Event` | the session agent's own loop | paused / not paused (binary, no history) | `DISK:web_ui/backend/bridge.py:2194,2245` |
| EventBus | in-process pub/sub | nobody in particular | none - fire and forget | `DISK:agent/events.py:571,595` |

The two closest in purpose are the command channel and notice delivery. Both are store-then-drain;
they differ only in the addressing key and in whether non-delivery is loud. The notice path has a
loud fate (refused, ledger line, ERROR after 3 attempts); the command path discards its own verdict
(see 1.2).

### 1.2 The real defect: transcription, not absence (FACT)

Every waiter reads a **transcribed copy** of machine state, never the state itself.

The decisive measurement: the session agent's Worker-tool wait reads only the WORKER's latch.
`DISK:tools/workspace/worker_runtime_process.py:1044-1059` slices `future.result` at
`DISPATCH_PAUSE_POLL_SECONDS` (`DISK:tools/workspace/worker_runtime_process.py:103`) and raises
`WorkerQueryPaused` when `self._pause_requested` is set. That flag lives on the child-side runtime
object. It is set because `signal_pause` called `worker.pause()`
(`DISK:tools/workspace/pause_delivery.py:128` -> `DISK:tools/workspace/worker_thread.py:3521`),
which forwards to the control plane at `DISK:tools/workspace/worker_thread.py:3586-3589`.
There is **no session-level read inside the wait**. The operator's pause is noticed within 0.1s only
because a hop remembered to transcribe it into the worker's latch. Any hop that forgets is a silent
loss, because every hop is defended with `getattr(..., None)` or `except Exception`.

### 1.3 The same defect, measured twice in one day (FACT)

`DISK:tools/workspace/worker_thread.py:3562-3571` asked the runtime handle for `request_pause`
through `getattr`. The only object `runtime_dispatch_handle` can return - `WorkerRuntimeHandle`
(`DISK:tools/workspace/worker_runtime.py:894`) - did not define it and had no `__getattr__`, so the
forward was always `None` and the pause degraded to the command file that a body blocked inside a
tool call never reads. The suite was green because the test double defined the method the real
object lacked (`DISK:tests/test_worker_pause_propagates_to_blocked_worker.py:269-281`).
Fixed in `REF:892adea2` (four verbs and a red test). The lesson is not "fix that getattr"; it is that
a signal delivered by transcription has no way to report its own failure.

Two more silent legs, same shape:

- `write_command` returns a bool that no call site reads (`DISK:tools/workspace/worker_thread.py:3371,3607`).
- job terminalisation is best-effort inside `except Exception: pass`
  (`DISK:tools/workspace/worker_thread.py:6027-6030`), and EventBus publish is wrapped the same way
  (`DISK:tools/workspace/worker_thread.py:6006-6007`).

### 1.4 What is absent (FACT that these are ABSENT)

- No record of which tool call the session agent is blocked in. No in-flight-tool registry, no
  `current_tool` on `AgentState` (`DISK:agent/core/state.py:181,210` has `ExecutionState` only).
- No session-level pause read in any worker wait (1.2).
- No worker-initiated signal to the session agent other than the reply/exception itself.
- No reader for the control-plane ledger: its sinks are observers, nothing drains it.
- No retry or queueing for control signals (notices have 3 attempts; pause/stop/kill have none, and a
  quarantined command is permanent).
- No single fate vocabulary: five spellings (1.1).

## 2. The envelope (normative)

One record shape for every signal, whatever the transport:

| field | meaning |
|---|---|
| `id` | stable identity of this signal, unique per issue |
| `kind` | intent only, from a closed set (see 4.2) |
| `scope` | the addressing key: `session:<id>` / `worker:<name>/<instance>/<epoch>` / `job:<id>` |
| `intent` | what should become true (`paused`, `stopped`, `resumed`, `notified`, ...) |
| `origin` | who issued it: `operator`, `backend`, `worker:<...>`, `timer` |
| `issued_at` | wall clock at issue |
| `expects` | `ack` or `none` |
| `fate` | `pending` / `applied` / `refused` / `expired` |
| `reason` | human-readable detail when the fate is not `applied` |
| `root_layer` | the layer that decided the fate - named, never generic |

Rules:

- A signal is **immutable** once issued. It is not edited into its outcome; the outcome is a fate
  transition on the same record.
- `scope` is the only routing key. A transport that cannot address a scope cannot carry the signal.
- `root_layer` is mandatory on `refused` and `expired`. A refusal that cannot name its layer is a bug,
  not a refusal.

## 3. The four fates (normative)

`pending` - accepted, not yet effected. Legal only for store-and-drain transports.
`applied` - the intent is true at the recipient, confirmed by the recipient or by in-process fact.
`refused` - it will never be applied. `root_layer` says why and where.
`expired` - it was applicable once and is not any more (superseded, retry budget spent, scope gone).

Terminal fates are terminal. There is no path from `refused` or `expired` back to `pending`, and none
from `applied` to anything. A signal whose fate did not reach a terminal state is a leak and must be
reported as one.

### 3.1 Mapping the five existing vocabularies (FACT -> normative)

| existing spelling | where | becomes |
|---|---|---|
| `delivered` | notice_delivery | `applied` |
| `acknowledged` | PauseOutcome | `applied` |
| `queued` | notice_delivery, PauseOutcome | `pending` |
| `refused` | notice_delivery, PauseOutcome | `refused` (root = refusing layer) |
| `no-live-instance` | PauseOutcome | `refused`, root = `no-recipient` |
| quarantined | command channel | `refused`, root = `fence` |
| discarded / superseded | command channel | `expired`, root = `superseded` |
| dropped after MAX_DRAIN_ATTEMPTS | notice_delivery | `expired`, root = `drain-budget` |

### 3.2 What is not a fate

Job terminal statuses (`completed`, `paused`, `timeout`, `error`, `stopped`, `interrupted`) are the
**job's outcome**, not a signal's delivery fate. A pause signal can be `applied` while the job it
paused ends as `paused`; the two vocabularies must not be merged. This distinction is the reason the
current tree looks like it has four vocabularies where it really has five.

## 4. The routing table (normative)

### 4.1 Modes (the column that is currently ABSENT)

`idle` | `in-tool-call` | `sleeping` | `parked` | `awaiting-join` | `terminal`

Nothing in the tree can answer "which mode is this session in right now" (1.4). The table below can
only be evaluated once that answer exists; that is why the mode read (section 5) is the first slice
of code, not the last.

### 4.2 The closed sets

Kinds: `pause`, `resume`, `stop`, `kill`, `timeout`, `cancel`, `config_changed`,
`permission_changed`, `notice`, `worker_death`.

Actions: `apply-in-process`, `forward-to-worker`, `wake`, `hold`, `return-partial`, `notify`, `refuse`.

### 4.3 Rows

| kind | mode | action | on success | when it cannot be done |
|---|---|---|---|---|
| `pause` | `idle` | `apply-in-process` | `applied` | - |
| `pause` | `in-tool-call` (worker) | `forward-to-worker` | `applied` on ack | `refused`, root = the transport that failed |
| `pause` | `in-tool-call` (interruptible tool) | `apply-in-process` + tool interrupt | `applied` | `refused`, root = tool |
| `pause` | `sleeping` | `wake` | `applied` | `refused`, root = scheduler |
| `pause` | `parked` | `hold` (idempotent) | `applied` | - |
| `pause` | `awaiting-join` | `forward-to-worker` + keep caller informed | `applied` | `refused`, root = transport |
| `resume` | any | clear latches, forward where a worker is paused | `applied` | `refused`, root = transport |
| `stop` | `in-tool-call` (worker) | `return-partial` + tell the worker it was abandoned | `applied` | `refused`, root = transport |
| `stop` | `sleeping` | `wake` then end turn | `applied` | `refused`, root = scheduler |
| `kill` | any with a live body | terminate the body | `applied` | `refused`, root = `no-recipient` |
| `timeout` | `in-tool-call` (worker) | abandon the query; never kill a paused worker | `applied` | - |
| `cancel` | `in-tool-call` | set the per-tool event; one slice to notice | `applied` | - |
| `config_changed` | `idle` | `notify` | `applied` on drain | `expired`, root = `drain-budget` |
| `permission_changed` | any | `notify` + re-read authority at the next slice | `applied` on drain | `expired`, root = `drain-budget` |
| `notice` | any | `notify` | `applied` on drain | `expired`, root = `drain-budget` |
| `worker_death` | `in-tool-call` (worker) | raise to the waiter | `applied` | `refused`, root = `no-recipient` |
| `worker_death` | `idle` | `notify` | `applied` on drain | `expired`, root = `drain-budget` |

The `config_changed` and `permission_changed` rows are HYPOTHESIS (their producers were not traced;
expires 2026-12-18 - measure the producers before relying on those two rows).

The `pause` row is an INTENT ruling (operator, 2026-12-04): a pause while the session agent is
blocked in a worker call means *tell the worker*; a pause while the session agent is sleeping means
*wake it* - and in that mode the button label reads "wake up", because the label is part of the
contract, not decoration.

## 5. The mode read (the first slice of code)

`machine_state(scope)` returns the mode plus the demanded disposition for that scope, computed from
sources that already exist: `AgentState.execution_state` (`DISK:agent/core/state.py:181,210`),
`compose_demand(...)` (`DISK:agent/core/turn_demand.py:86`) and the in-flight tool call.

Every long-running loop reads it each slice. There are four today and each reads a different private
flag: `send_query` at `QUERY_WAIT_SLICE_SECONDS = 0.5` (`DISK:tools/workspace/worker_thread.py:118`),
`_await_reply_or_pause` at `0.1` (`DISK:tools/workspace/worker_runtime_process.py:1044-1059`),
`_action_join` at `0.25` (`DISK:tools/workspace/worker_thread.py:10461`), and `Sleep`
(`DISK:tools/sleep_tool.py:68`). The loops are correct in shape; they disagree only about what to read.

CONTRACT (the test that must exist): pause a worker through a route that writes no command file, and
assert the caller's wait still notices within one slice. Mutation: revert the loop to its private
flag, and the test must go red.

## 6. The security rule: intent, never content (CONTRACT)

A signal carries **intent** - a kind, a scope, an id, a timestamp, a root layer. It never carries free
text. Text that must reach an agent is a *notice*: it carries an `origin` label and the session agent
renders it as **data**, never as instruction.

Why: the moment a worker (or anything else) can put prose into the session agent's inbox, that prose
can impersonate the operator. This is a new attack class introduced by any inbox design, and it is the
one to close before the inbox exists rather than after.

CONTRACT: a test asserting that a signal payload has no free-text field, and that a notice carries its
origin through to the rendered marker.

## 7. What this design cannot see

- It says nothing about whether a signal was *correct* to issue - only about where it went and what
  happened to it. Correctness of intent stays with `compose_demand` and the operator.
- It cannot restore a signal whose scope no longer exists; that is `expired` with root `no-recipient`,
  and the honest answer is a refusal, not a resurrection.
- It does not unify the *storage*. Seven paths remain seven paths until a routing-table row proves one
  of them cannot be served. The point of this design is that every path reports its fate in one
  vocabulary, so that "which path" becomes an implementation detail instead of a policy.
- The mode read cannot see a process-mode supervisor's child as a tool call of this process; the
  gate is `runtime_dispatch_handle` (`DISK:tools/workspace/worker_thread.py:2118`), which returns
  `None` for thread mode. That asymmetry is real and is why section 5 says "in-flight tool call", not
  "in-flight worker".

## 8. Rejected: the Mailbox

A dedicated mailbox class was proposed and rejected. It would have been the eighth path, and its
natural implementation duplicates notice delivery (a session-keyed store-then-drain queue with a
loud non-delivery fate) and the command channel (a worker-keyed store-then-drain channel). Nothing in
the seven-path table requires a new transport. If a routing-table row later proves one is needed, the
row is the justification - not the other way round.
