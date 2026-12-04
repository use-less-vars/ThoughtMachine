# Design: the control channel

Status: design note. No code in this file. Every claim carries a `file:line`.

## What already exists

There is no single control channel. There are eight disjoint mechanisms, each with its own
durability and its own vocabulary. A signal that lands in one of them is invisible to the
other seven, and the operator cannot tell which one answered.

| Mechanism | Where (file:line) | What it carries | Survives process death |
| --- | --- | --- | --- |
| Fenced command file | `tools/workspace/command_channel.py`: `COMMAND_FILENAME` L57, `CommandFence` L78, `write_command` L182, `claim_command` L250, `discard` L282, `quarantine` L295, `fence_rejection_reason` L327 | one action addressed to ONE worker incarnation, at `<workspace>/workers/<label>/command.json` | YES — it is a file, and a refused command is quarantined as `command.json.rejected-*` evidence instead of deleted |
| Command poller | `tools/workspace/worker_thread.py`: `_poll_command` L4254, `control_seq` fence L4339-4348, `_next_control_seq` L3952, `_current_control_seq` L3975 | stop L3330-3332, pause L3545-3547, resume L3642-3644 | NO — only a live poller drains it |
| Status mirror | `worker_thread.py` L6694-6706 writes `<worker_dir>/status.json` carrying `runtime_status`, `current_task`, `last_heartbeat`, `error`, `started_at`, `last_query_at`, `paused_manually`; read back at L3157-3166 | state, never the answer | YES — plain JSON, readable while the worker sleeps |
| Job registry | `tools/workspace/job_registry.py`: `register` L128, `update` L171, `terminalize` L183, `complete` L246, `job` L299, eviction L372 against `JOB_REGISTRY_MAX_JOBS` | the full result envelope of a `submit_query` job | NO — in memory, bounded, evicted |
| Control ledger | `agent/control_ledger.py`: `record` L327, `read_recent` L455, layout L129-132 (`workspaces/<id>/control/control-YYYYMMDD.jsonl` under the vault) | who decided, from which `root`, with what `outcome` | YES — append-only JSONL |
| Notice queue | `tools/workspace/notice_delivery.py`: `_pending` L155, `enqueue_notice` L174, `drain_notices` L412, `MAX_DRAIN_ATTEMPTS` L92, receipts through `_record` L232 | a notice waiting for the session next turn | NO — a process-wide dict |
| Pause delivery | `tools/workspace/pause_delivery.py`: `signal_pause` L128 over `_worker_registry`, `pause_session_workers` L199, statuses L46-52, `delivery` L216-228 | pause to workers visible to THIS process | NO — `delivery` is `in-process` or `none` |
| Body records | `tools/workspace/worker_bodies.py`: `write_body_record` L307, `load_body_records` L418, `identify_body` L468, record dir L76 and L135 | pid, starttime, server_pid, workspace_id; reaped at boot | YES — one JSON per pid |

## The question

An operator presses pause, or stop, or sends a notice, and then asks one question: **did it
land, and what happened?** Today the answer depends on which of the eight mechanisms carried
the signal, and three of them answer by omission rather than by refusal.

- `pause_session_workers` can return `no-live-instance` (`pause_delivery.py` L228). That is
  honest, and it is also the end of the answer: a worker in another server incarnation is
  invisible to it, and no command file is written on its behalf.
- `QUEUED` exists in the published vocabulary (`pause_delivery.py` L48, rendered L257) and the
  pause path never produces it, because nothing writes a pause to disk. The word is currently
  unreachable, which is why `delivery` is `in-process` or `none` (L216-228).
- The notice queue is process-wide on purpose (`notice_delivery.py` L155) and has no on-disk
  copy, so a restart drops every waiting notice. Only `MAX_DRAIN_ATTEMPTS` losses (L92, L412
  onward) reach the ledger — a process death does not.
- The answer itself is memory. `_emit_reply` (`worker_thread.py` L2964) puts the reply on a
  `queue.Queue` and writes nothing; the only durable trace of what the agent said is
  `context.json` (`worker_thread.py` L2486).
- The job registry holds the full envelope (`job_registry.py` L246) but only in the memory of
  the process that ran the job, in a bounded store that evicts (L372).

So the question this note answers: **what channel can a signal take when the sender cannot
see the receiver?**

## Decision

**1. Authority for control is the fenced command file, not an in-memory queue.** A signal
that must still be true after a restart is written as `command.json` under the worker
directory with a fence (`command_channel.py` L182, fence `CommandFence` L78). The reader
claims before it reads (`claim_command` L250), so a command written during a claim survives
for the next poll, and a command the worker refuses is quarantined rather than deleted
(`quarantine` L295). Queue entries are a convenience; files are the authority.

**2. The vocabulary stays the one already published.** `acknowledged` / `queued` / `refused`
/ `no-live-instance` (`pause_delivery.py` L46-52). `queued` may be used only in its strong
sense: a durable record exists and no live poller has claimed it yet. Until pause writes to
disk, a pause that cannot reach a worker must keep saying `no-live-instance` — that is a
true statement about this process, and it is the one that tells the operator to look
elsewhere.

**3. Every signal writes a ledger line, before it is delivered.** `record(kind, root=,
outcome=<status>, target=, workspace_id=, ...)` (`control_ledger.py` L327-339), exactly the
shape `notice_delivery._record` already uses (L232-257). The ledger is the durable proof that
a decision was taken; it is fail-closed on a missing workspace scope (`control_ledger.py`
L19-27) and warns-but-writes on a missing actor, which is the right asymmetry: the line must
not be lost because attribution is weak.

**4. Results are not the control channel job.** The answer lives in the job registry
(`job_registry.py` L246, read L299) and in `context.json`. A third party reconstructs state
from `status.json` (`worker_thread.py` L6694-6706) plus `context.json` plus the ledger,
**without waking the worker** — that read path already exists as a fallback at L3157-3166 and
is the model for any future reader.

## What this plan cannot see

- **Ordering is per-process.** A command stamped with `control_seq` can be superseded
  (`worker_thread.py` L4339-4348), but only a stamp from this process is comparable: a
  cross-process writer builds its own fence and leaves no stamp, so it "behaves exactly as it
  always has" and can never be superseded (L4332-4338). Two senders in two processes have no
  shared order.
- **An unclaimed command has no fate.** A `command.json` written for an incarnation whose
  poller is gone is never claimed, never quarantined, and never reaped. `worker_bodies.py`
  reaps bodies (`write_body_record` L307, `load_body_records` L418, `identify_body` L468), not
  commands. Nothing today turns an unclaimed command into a `queued` answer.
- **`queued` is unreachable in the pause path** (`pause_delivery.py` L216-228); the constant is documented at L47 as handed to the fenced command channel for a body in another OS process. Only the
  command file can make it true, and pause does not write one.
- **The ledger has holes.** A record with no workspace scope is dropped, not downgraded
  (`control_ledger.py` L19-27), so a signal from an unscoped caller leaves no durable trace at
  all. And pause/resume reach the ledger only from `worker_thread.py` (`worker_pause` L3511,
  L3579; `worker_resume` L3611, L3674) — a `no-live-instance` refusal in `pause_delivery.py`
  writes nothing, which is exactly the case an operator most needs recorded.
- **The registry forgets.** `JOB_REGISTRY_MAX_JOBS` with eviction at
  `job_registry.py` L372 means the answer to an old job can vanish while the worker is still
  alive. `status.json` and `context.json` therefore become the only durable answer source.
- **This file is not tracked yet.** `.gitignore` L143 ignores `docs/*` and only four notes are
  negated (L144-147); landing this one needs `!docs/DESIGN_CONTROL_CHANNEL.md` added there.

## Process-mode dispatch

The same `dispatch_query` has two different wait shapes, and the difference is a control
channel problem, not a performance detail.

**Thread mode** returns the return value of one in-process call (`worker_runtime.py` L1369,
`self._worker.send_query` L1390). The wait is sliced: `QUERY_WAIT_SLICE_SECONDS = 0.5`
(`worker_thread.py` L118), `slice_timeout = min(QUERY_WAIT_SLICE_SECONDS, remaining)` (L3131),
and every slice ends with an interrupt check (L3141-3143) that can return a paused or
cancelled reply early. A pause landing mid-turn is therefore observed within one slice.

**Process mode** posts a `DispatchQuery` frame, parks a `futures.Future` under its
`query_id`, and blocks on `reply = future.result(timeout=timeout)`
(`worker_runtime_process.py` L924, future registration L947, put L950-957, wait L957). On
timeout the pending future is dropped so a late reply cannot leak into the next dispatch
(L958-963) and `WorkerQueryTimeout` is raised with a terminal reply attached. That is correct
as correlation, and it means the wait is a single uninterruptible block: **the interrupt check
above is not in this path**, so a pause that a worker or an operator lands while a process-mode
query is in flight is not observable by the waiting caller until the reply arrives or the
timeout expires.

Consequences for the channel:

1. A control signal may be *accepted and obeyed* while the caller still sees a full-deadline
   wait. `acknowledged` therefore must never be derived from the wait returning.
2. Any future pause feature must either slice the process-mode wait on the same 0.5s boundary
   and run the same interrupt check, or resolve the pending future terminally on pause. Until
   one of those exists, process mode can only report `queued`/`refused`, never `acknowledged`,
   for a signal that must interrupt a running turn.
3. The ledger line is the only place that says a signal landed, which is decision 3 above and
   the reason it is stated as a rule rather than a nicety.

