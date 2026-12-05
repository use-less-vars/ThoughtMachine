## What this changes

Five small commits that make "pause while the supervisor is blocked in a worker call" a policy instead of a branch — and make the CHILD answer when it is paused.

| commit | what it does |
| --- | --- |
| `991840fa` | `PAUSE_WHILE_IN_FLIGHT_QUERY` — one constant, one read site, `PAUSE_HOLD` default |
| `81c3df86` | pins the DEFAULT (the first version's mutants survived) and pins a test the first commit broke |
| `3d9fb0e4` | a paused reply is a VERDICT, not an answer — it used to be handed back as the query's result |
| `c8c8193e` | the paused child answers the in-flight query at the pause instant |
| `f047c801` | pins "one pause reply per query" with a test that counts frames |

Switching, in `tools/workspace/worker_runtime_process.py`:

```python
PAUSE_WHILE_IN_FLIGHT_QUERY = PAUSE_HOLD   # or PAUSE_ABANDON
```

| policy | what the waiter does |
| --- | --- |
| `PAUSE_HOLD` (default) | keeps waiting, bounded by the query's own budget; hands over the child's reply when it arrives |
| `PAUSE_ABANDON` | gives up at the next 0.1 s slice and reports `WorkerQueryPaused` at once |

Neither value can surface a pause as a TIMEOUT: a timeout is the one verdict whose answer is to kill the worker, and a pause means "stop working", not "stop existing".

## Receipts

| instrument | result |
| --- | --- |
| the four pause test files | 21 passed |
| repo-wide `-k "pause"` | 218 passed, 4 skipped, 0 failed |
| `-k "worker_runtime or dispatch or deliver_query"` | 371 passed, 4 skipped |
| the cross-process pause test | 0.85 s, UNPINNED under the real default (it was a 120 s hang) |
| mutation: default -> `PAUSE_ABANDON` | killed — `assert 'abandon' == 'hold'` |
| mutation: a second read site | killed — "read at 2 sites (lines [1106, 1153])" |
| mutation: unconditional boundary emission | killed — "one query got 2 pause replies" |
| the pre-fix ranking (observed, not a mutant run) | a pause arrived as a successful answer; `3d9fb0e4` fixed it |

Every mutation was restored byte for byte and hash-verified; no residue.

## What changed in behaviour, plainly

Before: a pause during a blocked dispatch either abandoned the query at once (the old default), or — with the first draft of `PAUSE_HOLD` — left the caller waiting out its whole budget, because the child never answered.

Now: the child answers the in-flight query the moment it is told to pause, so the caller learns "paused" in well under a second and the worker is left alive.

## Open, not done

- The paused worker's conclusion text no longer reaches the DISPATCH CALLER: the instant frame carries `content: ""` and the boundary frame is suppressed. It still reaches the session transcript. Deliberate, and stated in `c8c8193e`.
- A pause arriving while the worker is IDLE emits one orphan frame into a finished query's queue. Harmless; clearing `_current_query_id` / `_current_reply_queue` at query completion is the fix.
- The latch's other half is unpinned: removing the per-query reset at dequeue would leave a second query unanswered, silently.

## Re-run everything

```
python3 -m pytest tests/test_pause_in_flight_policy.py \
  tests/test_pause_reaches_sleep_tool.py \
  tests/test_worker_runtime_async_pause.py \
  tests/test_worker_pause_propagates_to_blocked_worker.py -q
python3 -m pytest tests/ -q -k "pause"
```

Mutation A: set the constant to `PAUSE_ABANDON` and expect `test_hold_policy_keeps_waiting_and_hands_over_the_childs_reply` to fail.
Mutation B: add `_ = PAUSE_WHILE_IN_FLIGHT_QUERY` anywhere and expect `test_the_policy_is_read_at_exactly_one_site` to fail.
Mutation C: make the turn-boundary emission unconditional (worker_thread.py, the `elif self._pause_replied_query_id != self._current_query_id:` guard) and expect `test_a_query_the_pause_answered_gets_no_second_pause_reply` to fail.
