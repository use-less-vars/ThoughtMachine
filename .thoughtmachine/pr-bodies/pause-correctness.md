# Pause: make it reach a busy worker, and stop it erasing what it already has

## What was broken

- **A pause could not reach a worker blocked in a tool.** It travelled over
  `command.json` only, polled *between* events; a body parked in a long tool
  emits none. The supervisor then sat out its whole budget and answered
  `WorkerQueryTimeout`, whose handler **KILLS** the worker.
- **`Controller.pause()` rewrote durable history and popped the in-flight
  `tool_calls`**, so the live result arrived as an orphan (no call to pair with)
  and the model, having lost the call, reported phantom work.

## What each commit does

**6bccf147 — propagate pause to a worker blocked inside a tool call**
- `request_pause()` raises a local latch *first* (so the waiter stops waiting even
  if the child never answers), then sends `control pause` to the child.
- `dispatch_query` slices its wait (`DISPATCH_PAUSE_POLL_SECONDS = 0.1`) and raises
  the new `WorkerQueryPaused` instead of `WorkerQueryTimeout`: a pause must never
  license a kill.
- `WorkerThread.pause()` hands the pause to a process-mode body over the control
  plane, so the child runs its own `pause()` now (park event, reading mode, and
  the tool call in flight unwinds).
- `tests/test_worker_pause_propagates_to_blocked_worker.py` — 3 tests.

**fb30fc1e — a pause notice must never erase a tool result already received**
- `Controller.pause()` no longer rewrites history or pops in-flight `tool_calls`, so
  a result arriving after the pause keeps the call it pairs with (also
  `agent/core/agent.py`, `session/context_builder.py`).
- `tests/test_pause_tool_result_evidence.py` — 4 tests.

**878606af — measure that an in-flight `Sleep` actually wakes**
- Unmeasured until now: the earlier live attempt was invalid because the pause
  never reached the worker, so "sleep(120) returned at 120 s" proved nothing.
- Answer, read off the code: **WakesEarly**. `tools/sleep_tool.py:184-207` waits in
  0.1 s slices (pause check `:191`); `tools/workspace/worker_thread.py:4792` binds
  the worker's own `_park_event` as that pause event, on the thread that runs the
  tool (`agent/core/tool_executor.py:407 -> :1135`); `WorkerThread.pause()` sets it
  unconditionally (`:3480`), reached by the child via `worker_runtime_main.py:475`.
- Measured, `sleep(10)`: in-process woken **0.001 s** after the pause (elapsed
  0.3 s); in a real child process a `control pause` ended it after **0.1 s**,
  pause->wake **0.093 s**, the abandoned dispatch returned after **0.100 s** with
  `WorkerQueryPaused`.
- Negative control (pause never lands): sleep runs its full 1.5 s budget and
  reports `ok=True`, so the assertions red — the test is sensitive, not vacuous.

## Receipts
```
tests/test_pause_reaches_sleep_tool.py                  2 passed  (new)
tests/test_pause_tool_result_evidence.py                4 passed
tests/test_worker_pause_propagates_to_blocked_worker.py 3 passed
= 9 passed in 6.09s
```

## Not verified
- **No live end-to-end pause test has passed since the fix**: no real UI/LLM turn
  was paused mid-tool. Every piece of evidence above is test-level.
- **CI has not been run** on these commits.
- Only `Sleep` was timed; container exec and provider waits share the same
  binding but were not measured here.
