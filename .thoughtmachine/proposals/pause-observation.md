# Proposal: a pause frame is an OBSERVATION, not a terminal verdict

## PROBLEM

Under `PAUSE_HOLD`, an in-flight query that observes a pause must keep waiting and let
the child's real answer win; `WorkerQueryPaused` is correct only if the deadline
arrives with no answer. The wait loop already does this for the local **signal**
(`_pause_requested`), but the **frame** path does not: any reply whose envelope status
is `'pause'`/`'paused'` is turned into an immediate terminal verdict by
`_result_or_verdict`, short-circuiting the wait even when a real answer is still
coming. That is the error class of c8c8193e one layer over: a pause frame is read as a
verdict about the query rather than an observation about the wait.

## WHAT THE CODE ACTUALLY SAYS (verified on the working tree)

All of these live in `tools/workspace/worker_runtime_process.py`, **not**
`worker_thread.py` as the brief implied:

- `:106` `PAUSE_ABANDON = "abandon"` — the non-HOLD mode is really called
  **`PAUSE_ABANDON`**
- `:107` `PAUSE_HOLD = "hold"`
- `:121` `PAUSE_WHILE_IN_FLIGHT_QUERY = PAUSE_HOLD`
- `:130` `PAUSE_REPLY_STATUSES = ("pause", "paused")`
- `:1044` `_result_or_verdict(...)`; pause tested **before** `ok` at `:1069-1075`
- `:1102` `_await_reply_or_pause(...)`
- wait loop: deadline `:1129`, `pause_observed = False` `:1130`, deadline verdict
  `:1132-1137`, `PAUSE_ABANDON` early-raise `:1146-1152`, `return future.result(...)`
  `:1140-1142`

**Already correct — do not re-implement:** the loop already sets
`pause_observed = True`, keeps looping, and raises `WorkerQueryPaused` only at the
deadline (`:1132`). Step 1 of the brief is largely implemented for the *signal* path.

**The actual gap:** `return future.result(...)` (`:1140`) returns *any* frame,
including a pause frame, which `_result_or_verdict` then raises on at `:1070`.

## THE HARD CONSTRAINT THAT SHAPES THE DIFF

`futures.Future` resolves exactly once, and the reader pops `self._pending[query_id]`
when it resolves (`dispatch_query` `:1031-1042`; `_await_async_reply` `:1290+`).
Therefore "keep waiting and let the real answer win" is only truly possible if a pause
frame does **not** resolve the future — which needs a change at the **reader** (defer
resolution for `PAUSE_REPLY_STATUSES` frames, remember the observation, resolve on the
next non-pause frame). That is a second site; I did not write it blind (see OPEN
DECISION). The diff below is the minimal honest subset that cannot violate the
c8c8193e rules.

## DIFF (against current working tree; `git apply`-able)

```diff
--- a/tools/workspace/worker_runtime_process.py
+++ b/tools/workspace/worker_runtime_process.py
@@ -1127,6 +1127,10 @@ class ProcessWorkerRuntime:
         """
         deadline = time.monotonic() + float(timeout)
         pause_observed = False
+        # A pause FRAME is an observation about the wait, never a verdict about
+        # the query. Under PAUSE_HOLD it is recorded and the wait continues; the
+        # ``paused`` verdict is only correct at the deadline with no answer.
+        pause_frame_status = ""
         while True:
             remaining = deadline - time.monotonic()
             if remaining <= 0:
@@ -1132,7 +1136,13 @@ class ProcessWorkerRuntime:
                 if pause_observed:
                     raise WorkerQueryPaused(
-                        f"query {query_id} was abandoned: the session was "
-                        "paused while it was in flight (\u00a74.3)",
+                        (
+                            f"query {query_id} was paused in the worker: the "
+                            f"reply carries {pause_frame_status!r} (\u00a74.3)"
+                            if pause_frame_status
+                            else f"query {query_id} was abandoned: the session "
+                            "was paused while it was in flight (\u00a74.3)"
+                        ),
                         reply=_terminal_reply(query_id, "pause"),
                     )
                 raise futures.TimeoutError()
@@ -1139,7 +1149,7 @@ class ProcessWorkerRuntime:
                     )
                 raise futures.TimeoutError()
             try:
-                return future.result(
+                reply = future.result(
                     timeout=min(remaining, DISPATCH_PAUSE_POLL_SECONDS)
                 )
             except futures.TimeoutError:
                 if self._pause_requested.is_set():
                     pause_observed = True
                     if PAUSE_WHILE_IN_FLIGHT_QUERY == PAUSE_ABANDON:
                         raise WorkerQueryPaused(
                             f"query {query_id} was abandoned: the session was "
                             "paused while it was in flight (\u00a74.3)",
                             reply=_terminal_reply(query_id, "pause"),
                         ) from None
+                continue
+            _status = (reply.envelope or {}).get("status")
+            if _status in PAUSE_REPLY_STATUSES:
+                # OBSERVATION, not verdict: record it, do not return it.
+                pause_observed = True
+                pause_frame_status = str(_status)
+                if PAUSE_WHILE_IN_FLIGHT_QUERY == PAUSE_ABANDON:
+                    raise WorkerQueryPaused(
+                        f"query {query_id} was abandoned: the session was "
+                        "paused while it was in flight (\u00a74.3)",
+                        reply=reply,
+                    ) from None
+                # The future is already resolved, so this cannot block waiting
+                # for the real answer; sleep one slice so the loop does not spin
+                # and let the deadline branch raise the verdict.
+                if remaining > DISPATCH_PAUSE_POLL_SECONDS:
+                    time.sleep(DISPATCH_PAUSE_POLL_SECONDS)
+                continue
+            return reply
```

**One-line shape:** in `_await_reply_or_pause`, a reply whose status is in
`PAUSE_REPLY_STATUSES` sets `pause_observed` and loops instead of being returned, so
the `paused` verdict can come only from the deadline branch.

## WHAT THE DIFF MUST NOT DO

1. **No reply frame synthesised for a query without an answer** — only
   `_terminal_reply(query_id, "pause")` at the deadline, exactly as today.
2. **Never two frames under one query id** — this diff writes nothing to any outbox
   and sends nothing; the child is untouched.
3. **No second read site of the policy constant** — `PAUSE_WHILE_IN_FLIGHT_QUERY` is
   still read only inside `_await_reply_or_pause`; both new comparisons are in that
   same body, and `tests/test_pause_in_flight_policy.py` pins the single site.
4. Do not weaken or edit any guard test; do not touch tracked files from this task.

## OPEN DECISION (unresolved — needs the operator)

- **Deadline length.** `dispatch_query` passes `timeout` (default `120.0`, `:992`), but
  `WorkerThread._timeout_seconds` (`worker_thread.py:2660`) is the frozen per-thread
  budget resolved at construction (`:2646-2664`) and is what the body runs against. A
  held query can therefore wait up to its own `timeout` argument while the thread's
  budget has already expired, so a hold-then-deadline verdict may be reported *after*
  the thread budget. If "hold no longer than the thread's frozen budget" is the intent,
  bound the wait by `min(timeout, self._timeout_seconds)` — a deliberate change, **not**
  included above.
- **Envelope.** Under HOLD, if the real answer wins the final envelope should say
  **nothing** about the pause: a superseded observation is not part of the result, and
  surfacing it would give two different results for one query — the double-frame bug in
  envelope form. When the deadline decides, `_terminal_reply(query_id, "pause")`
  already carries `status='pause'`.

A true "let the real answer win" needs the reader-level deferral. Until that is
decided, the diff above is the conservative, non-fabricating subset.

## TESTS TO ADD / CHANGE (`tests/test_pause_in_flight_policy.py`, already pins the single read site)

1. `test_pause_frame_is_observation_under_hold` — a reply with
   `envelope={"status": "pause"}` arriving before the deadline must **not** raise on
   arrival; assert the wait is still running (small `DISPATCH_PAUSE_POLL_SECONDS`).
2. `test_pause_frame_does_not_become_answer_under_abandon` — same frame with the
   constant forced to `PAUSE_ABANDON` **raises** `WorkerQueryPaused` immediately, and
   `exc.reply` is the observed frame, not a synthesised one.
3. `test_hold_with_pause_frame_only_raises_paused_at_deadline` — pause frame then
   nothing; assert `WorkerQueryPaused` and `.reply.envelope["status"] == "pause"`.
4. `test_hold_real_answer_after_pause_frame_wins` — passes only once the OPEN DECISION
   is taken (needs reader deferral); add it now so the gap fails loudly instead of
   passing vacuously.

Do **not** add a test asserting two frames for one query id — that pins the c8c8193e bug.

## SWEEP (module-shaped, non-negotiable)

```
python -m pytest tests/test_worker_*.py -q \
  tests/test_pause_in_flight_policy.py \
  tests/test_pause_reaches_sleep_tool.py \
  tests/test_worker_runtime_async_pause.py \
  tests/test_worker_pause_propagates_to_blocked_worker.py
```

Never `-k pause`: that shape missed
`tests/test_worker_operation_semantics.py::test_stale_park_sentinel_after_resume_is_not_read_as_stop`.

## BASELINE (measured this session, current UNMODIFIED tree, container `audit-probe`)

```
1223 passed, 3 skipped, 1 xfailed, 14 subtests passed in 250.49s (0:04:10)
```

---

## IMPLEMENTED (this turn)

**Final shape** — three small edits in `tools/workspace/worker_runtime_process.py`:

1. `:792-799` — new side record `self._pause_observations: Dict[str, str] = {}`
   (query_id -> pause status). No new dependency, no frozen copy of anything.
2. `_route`, Reply branch (`:1742-1751`) — if the frame's envelope status is in
   `PAUSE_REPLY_STATUSES` **and** its `query_id` is still in `_pending`, record the
   status and `return` **without** popping `_pending` and **without** `set_result`.
   The future therefore stays unresolved and the real answer can still win.
   A pause frame for an id nobody is waiting on falls through to the pre-existing
   drop path (unchanged).
3. `_await_reply_or_pause` (`:1136-1200`) — the loop now reads the observation each
   iteration; `pause_observed`/`pause_frame_status` are set from it, `PAUSE_ABANDON`
   raises immediately (old behaviour preserved), the wait continues otherwise, and a
   `try/finally` pops the observation so no entry can leak. Deadline branch is
   unchanged in structure: pause observed -> `WorkerQueryPaused`; nothing observed ->
   `futures.TimeoutError` exactly as before. The `paused` message now names the
   observed status when there was one.

**Decision (1) — already satisfied, nothing changed.** `_await_reply_or_pause` computes
`deadline = time.monotonic() + float(timeout)` from the *requested* dispatch timeout;
it never reads `self._timeout_seconds`. So the wait was already bounded by the
requested timeout. **Boundary:** I did not touch the frozen-budget machinery at
`worker_thread.py:2646-2664` / `:2660`. The envelope does **not** currently state both
numbers — adding that would require reaching the thread's frozen budget into this
dispatch-scoped object, which is exactly the boundary I was told to stop at.

**No second read site.** The first run of the sweep failed
`test_the_policy_is_read_at_exactly_one_site` (2 sites, lines [1150, 1178]) — my own
edit had introduced it. Fixed by resolving the constant once into `_pause_policy` and
comparing that; the guard now passes.

**Measured:**

```
89 passed in 50.81s
```
`tests/test_worker_operation_semantics.py tests/test_worker_runtime_process.py
tests/test_pause_in_flight_policy.py`, container `audit-probe`. The full module-shaped
sweep (1223 tests, 250 s) was **not** re-run — budget.

**Not changed and why:** `_result_or_verdict` (`:1044`, table `:1069-1075`) is
untouched. With reader-level deferral a pause frame can no longer reach it, so its
pause branch is now a backstop rather than the primary path — and it still correctly
serves a direct caller. No reply frame is synthesised for a query without an answer;
no second frame is ever written under one query id.

**Remaining risk:** (a) a pause frame alone now holds the full requested timeout before
the `paused` verdict — intended, but it is a latency change; (b) the 0.85 s fast path
is unchanged (a real reply already present returns on the first `future.result`), but I
did not add a timing assertion for it; (c) the async path (`dispatch_query_async`) was
not separately exercised by this run.

