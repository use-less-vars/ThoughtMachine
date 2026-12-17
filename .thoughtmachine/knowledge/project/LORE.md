---
tier: 1
title: LORE - why this machinery is weird
owner: housekeeping
created: 2026-12-03
last_verified: 2026-12-03
verified_against: []
expires_when: never
---

# LORE - why this machinery is weird

LORE records the places where the code is surprising and the surprise is deliberate.
Read it before you conclude that something is a bug: Tier 1, append a log line on edit.

---

## WorkerThread is a real thread, yet workers are processes

**The surprise.** `WorkerThread` is a genuine OS thread -- `class WorkerThread(threading.Thread)`
at `tools/workspace/worker_thread.py:2476`, whose docstring (`:2477-2480`) describes a daemon
thread on the host, and which passes `daemon=True` at `:2526`. Yet the runtime mode is either
`'thread'` or `'process'` (`tools/workspace/worker_runtime.py:73`) and it **defaults to
`'process'`** (`:90`).

**The citation.** The class is the **body** shared by both substrates. `tools/workspace/worker_runtime.py:84-89`
states that the production spawn site leaves the mode unset, so a spawned worker is served by a
real child process, and that `=thread` remains the explicit opt-in. The child rebuilds the same
class: `tools/workspace/worker_runtime_main.py:929`. And `tools/workspace/worker_thread.py:2518-2523`
records that an object has to know whether it **is** the body or the supervisor's handle -- `start()`
refuses to run a body for an object that is not the child. Spawn site:
`tools/workspace/worker_thread.py:9044-9058`.

**Trap.** `worker_thread.spawn` is not a method. It is a telemetry **source label**
(`tools/workspace/worker_thread.py:8977-8983`) used for `TimeBudget` attribution. Grepping it finds
no callee.

**Why it matters.** Reading "WorkerThread" and concluding "workers are threads" gives you the wrong
concurrency model, the wrong kill path, and the wrong place to look for a crash.

---

## A token budget is not a stop authority (and must not be wired as one)

**The surprise.** `compose_demand` (`agent/core/turn_demand.py:85`) takes exactly
`(*, kill, stop, timeout, paused)`. There is no budget parameter, and
`tests/test_turn_demand.py:194` pins that parameter set.

**The citation.** `agent/core/turn_demand.py:12-17`, verbatim: "A budget is not one of these
authorities... crossing one narrows the allow-list... Nothing is stopped or paused by a budget, so
no demand is composed for one." And `agent/core/turn_demand.py:25-27`, verbatim: "This module is
pure and wires nothing... it lands first so that the call sites can be moved onto it one at a time".

What actually happens when the token budget is crossed: it becomes a restriction **reason**, not a
stop. `agent/core/state.py:664-668` sets reason `'token'`, which grants exactly Respond +
SummarizeTool + WRITE_ESCAPE_TOOLS and is the **only** reason that grants the escape set; it is
consumed at `agent/core/state.py:647` and `:687`. `DemandSource.BUDGET` is declared
(`agent/core/turn_demand.py:50`) and produced nowhere.

**Why it matters.** The frequent proposal "wire the budget into `compose_demand` so it stops the
turn" would break the one path that lets an agent finish writing and summarise. The narrowing **is**
the mechanism.

---

## There is no worker mailbox

**The surprise.** Every use of the word "mailbox" in this repo is one of two other things: the
config-update mailbox (`agent/core/agent.py:788`, `tools/workspace/worker_runtime_main.py:556`) or
the addendum writer (`session/addendum.py:346`, `AddendumQueue` `:604-616`), which operates inside
one turn.

**The citation.** `_next_query_queue` looks like a mailbox. It is allocated at `agent/core/agent.py:634`
and `:1123` with no put and no get anywhere, and its three-method API is three `pass` stubs:
`agent/core/agent.py:2831` `reset`, `:2837` `submit_next_query`, `:2845` `_wait_for_next_query`.

What messaging actually exists: parent<->worker goes through `job_registry` plus in-process
`_input_queue`/`_output_queue` keyed by `job_id`. The `submit_query` docstring
(`tools/workspace/worker_thread.py:10061-10066`) says replies land on the shared `_output_queue` and
are drained as stale by any later `send_query`. In process mode a submission becomes a runtime frame
(`tools/workspace/worker_thread.py:10098-10100`).

**Why it matters.** "Queued follow-up" is not a feature; nobody is reading it. Do not build on
`_next_query_queue`.

---

## Other oddities worth knowing before you file a bug

- **Three deliberate `pass` no-ops.** `agent/core/agent.py:2831`, `:2837`, `:2845`. They are
  stubs kept as names on the live class; calling them does nothing and is meant to do nothing.

- **A `threading.Thread` that refuses to start itself.** `tools/workspace/worker_thread.py:3786-3811`:
  when the runtime mode is not `'thread'` and the object is not the child, `start()` returns instead
  of starting an in-process body.

- **The boot reaper SIGKILLs worker bodies.** `tools/workspace/worker_bodies.py:105-107`, with
  `REAP_TIMEOUT_S = 2.0` at `:100`. A worker body that does not honour shutdown in two seconds is
  killed, not asked again.

- **`scripts/check_kb_staleness.sh:13` deliberately abolishes mtime staleness**, and explains why in
  a comment headed "WHY CONTENT AND NOT MTIME". Content digests, never timestamps.
