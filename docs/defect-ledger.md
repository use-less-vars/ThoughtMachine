# Defect ledger — measured defects

**Kind:** record, append-only. An entry is a claim plus the `file:line` anchors that can
falsify it. If an anchor no longer points at what its sentence claims, the sentence is
stale — not the code. A defect that is later fixed gains a `Status:` line; its anchors are
never rewritten to match the fix.

**Measured on:** `dev` @ `c128e57c`. Read-only measurement — file reads and greps only.
Every anchor below was read in the working tree; no claim here was verified by running it.

---

## D1 — A paused turn persists its partial text and drops the reasoning

**Status:** open, unowned.

**Claim.** When a turn is paused mid-stream, the draft written to conversation history
carries the assistant text and nothing else. The reasoning produced in the same turn is
attached to the pause **event** and never to the row that survives the pause — so the
`paused_draft` row, which is what the server-authoritative history replays, loses it.

**Anchors (MEASURED).**
- `agent/core/agent.py:2664` — `marker = '[Paused by the user - partial draft, resumable]'`.
- `agent/core/agent.py:2665-2668` — `_finalize_paused_stream` stores
  `{'role': 'paused_draft', 'content': f'{content}\n{marker}' if content else marker}`.
  `role` and `content` are the ONLY keys in the stored row.
- `agent/core/agent.py:2048` — `content += stream_event.text` is reached only under
  `if isinstance(stream_event, TextDelta)`; the reasoning delta accumulates in a different
  buffer, so `content` can never contain it.
- `agent/core/agent.py:2679-2680` — `if reasoning is not None: paused_event['reasoning'] = reasoning`.
  The reasoning is attached to the pause EVENT only.
- `web_ui/frontend/src/components/SessionTab.jsx:1294-1331` — the `stream_paused` handler
  reads `msg.text` (`:1311`) and never reads `msg.reasoning`; what it appends locally is
  `{role: 'paused_draft', content: pausedPartial}`.
- `web_ui/frontend/src/components/SessionTab.jsx:1298-1301` — the surrounding contract:
  `conversation_changed` is a server-authoritative REPLACE of the whole history, so the
  stored row — not the event — is the durable transcript.

**Consequence (measured).** After the pause, the text the user watched arrive is preserved
verbatim, and the reasoning that produced it exists only on an event that has already been
consumed by the time anything reads the transcript back.

**NOT MEASURED — the residual.** Whether a rendered Thinking block survives a page reload
depends on whether some replayable transcript/event log stores the pause event. Not
established here: the `stream_paused` frame is live, history is replaced from the stored
conversation, and no replay store was traced. The filed claim is therefore about the
**persisted row** (durable, and it has no reasoning field), not about the live render (which
the user did see).

---

## D2 — The resume notice asserts a state it never reads

**Status:** open, unowned.

**Claim.** The resume notice is the counterpart of the pause nudge, but the two do not test
the same thing. The pause nudge re-reads the live restriction before asserting anything and
returns when the restriction is not `'pause'`. The resume notice tests only a one-shot flag
armed at the instant of the release and never re-reads `state.restriction_reason` — so a
pause → resume → pause sequence delivers the sentence "Tool calls are allowed." into history
while the session is paused and tool calls are in fact refused.

**Anchors (MEASURED).**
- `agent/core/agent.py:1620-1625` — the notice:
  `make_system_notice('You are resumed. The pause is lifted. Tool calls are allowed.', kind='resume_notice', resume_notice=True)`,
  then `self._add_to_conversation(notice)` — written straight to history, deliberately not
  buffered in `_pending_warnings`.
- `agent/core/agent.py:1617-1619` — the ONLY gate: `if not getattr(self, '_resume_notice_pending', False): return`,
  then the flag is cleared and the notice is built. No read of `self.state.restriction_reason`.
- `agent/core/agent.py:1572-1573` — the pause side's gate:
  `if getattr(self.state, 'restriction_reason', None) != 'pause': return`. The pause nudge
  reads the state it asserts; the resume notice does not.
- `agent/core/agent.py:1539-1540` — the flag is armed in `leave_reading_mode()` under
  `if prior_reason == 'pause': self._resume_notice_pending = True`.
- `agent/core/agent.py:1400-1499` (`enter_reading_mode`) — sets `state.restrict(reason)` and
  `_pause_requested` and does **not** clear `_resume_notice_pending`. A pause that lands
  after the arming therefore leaves both set, and the armed notice still fires.
- `agent/core/agent.py:1610-1613` — the docstring's own model of "once per resume" is the
  flag, not the state ("calling resume twice does not (leave_reading_mode() returns False
  the second time ...)"). That covers resume-twice; it does not cover resume-then-pause.

**Reachability.** pause → resume (arms the flag; the notice is not built there, it is
materialised on the turn thread at the start of the NEXT turn) → pause again before that
turn starts. The next turn then opens with "Tool calls are allowed." while
`restriction_reason == 'pause'` is in force and the executor refuses every call. Derived
from the anchors above; **NOT MEASURED** as a live run.

**Why it matters.** The notice's stated purpose is to unlatch the model from the pause
contract, whose pause side says "The session stays paused until it is resumed"
(`agent/core/agent.py:1581-1582`). A notice asserting the opposite of the live state latches
it the wrong way, and it is written directly into history, so the very next LLM call reads it.

---

## D3 — A mid-stream pause produces no pause notice at all

**Status:** open, unowned.

**Claim.** The pause-side system notice (`'You were paused by the user...'`,
`kind='pause_nudge'`) is a reading-mode **checkpoint** delivered at the after-LLM hook, and
it is skipped unless tool calls are pending. A pause pressed while the model is streaming
text or reasoning therefore reaches history as nothing at all: the model is never told it
was paused. The only trace is the marker-only `paused_draft` row (D1).

**Anchors (MEASURED).**
- `agent/core/agent.py:1574` — `if not self._pause_nudge_sent and tool_calls:`. The nudge
  (`:1575-1588`) is built inside this guard and nowhere else, so with nothing pending no
  Message is constructed and `_pause_nudge_sent` is never set.
- `agent/core/agent.py:1572-1573` — the outer gate
  `if getattr(self.state, 'restriction_reason', None) != 'pause': return`. Satisfied during a
  pause; it is not what suppresses the notice.
- `agent/core/agent.py:2037-2040` — the mid-stream branch (`compose_demand` call at `:2029`):
  `if stream_demand.demand is Demand.PAUSE:` → `paused_midstream = True` (`:2039`) → `break`
  (`:2040`).
- `agent/core/agent.py:2097-2104` — everything between that `break` and the end of the turn:
  `if paused_midstream: yield from self._finalize_paused_stream(...)` (`:2097-2103`) then
  `return` (`:2104`). No call to `_apply_pause_reading_mode()`, no notice constructed, no
  `_pending_warnings` flush — the turn ends without any checkpoint.
- `agent/core/agent.py:2648` (`_finalize_paused_stream`) — writes the `paused_draft` row
  (`:2664-2668`) and the `stream_paused` event (`:2672-2683`); constructs no notice.
- **All call sites of `_apply_pause_reading_mode(`** (two, both unreachable from the
  mid-stream break because `:2104` returns first):
  - `agent/core/agent.py:2278` — after-LLM hook, `self._apply_pause_reading_mode(tool_calls)`.
    `tool_calls` is the loop-local list initialised to `[]` at `:1977`; it is never `None`
    there but is routinely **empty** (text-only or reasoning-only response).
  - `agent/core/agent.py:2429` — after-turn checkpoint, same local `tool_calls`; same
    conclusion — never `None`, commonly empty.
  So at **both** sites the guard at `:1574` skips the nudge whenever the response carried no
  tool calls.
- `agent/core/agent.py:1617-1625` — the resume notice is gated on `_resume_notice_pending`
  only, never on tool calls, which is why the resume side fires in exactly the case the pause
  side does not (see D2 for the other asymmetry).

**Live evidence (MEASURED, this session).** Operator pressed Pause while the assistant was
streaming its reasoning. The transcript showed **no** pause-side system message. On resume it
showed `'You are resumed. The pause is lifted. Tool calls are allowed.'`, and the model's
context after the resume contained only the `paused_draft` marker and no notice of the pause.

**Consequence (measured).** Pause during a stream is silent to the model: it learns it was
paused only indirectly, from the restriction refusing a later tool call, and the pause →
resume pair delivers the "tool calls are allowed" half of the contract with its "you were
paused, summarise and Respond" half never having been sent.

**Reachability.** Any pause that lands while the response is streaming — i.e. between the LLM
call and the after-LLM checkpoint — hits `Demand.PAUSE` at the next stream event and takes the
`:2037-2103` path. Reproduced live; not merely derived from the anchors.

---

## D4 — A paused worker's answer is produced, then discarded, and the caller waits out its whole budget to be told the query was abandoned

**Status:** fixed in a3dfae4a on branch fix/paused-reply-delivered (pending merge); a paused reply now resolves the waiting dispatch and is handed to the caller as an INTERMEDIATE report (status paused, intermediate true, the worker's text, partial evidence beside it, and an instruction to report it and stop); the job is closed as paused, never completed; an unanswered pause still raises WorkerQueryPaused and a reply nobody waits for is still dropped.

**Claim.** When an operator pause lands while a synchronous `worker` query is in flight, the child emits a paused reply whose `content` is the answer the worker produced — and the process-mode router records that frame as an *observation about the wait* and never resolves the waiting future with it. Under the shipped in-flight policy (`PAUSE_WHILE_IN_FLIGHT_QUERY = PAUSE_HOLD`), whose own docstring promises the caller "gets what the paused child produced", the wait therefore cannot end when the answer exists: it runs to the deadline of `effective + QUERY_WAIT_GRACE_SECONDS` and then raises `WorkerQueryPaused` with a *synthetic* terminal reply, whose handler explicitly refuses to report the child's reply as an answer. The measured 481.05 s is that budget consumed in full (420 + 60 = 480), not a slow worker, not a timeout verdict, and not a polling loop that drifted.

**Anchors (MEASURED).**
- `tools/workspace/worker_runtime_process.py:1751-1754` — `_status = (message.envelope or {}).get("status")` → `if _status in PAUSE_REPLY_STATUSES and message.query_id in self._pending:` → `self._pause_observations[message.query_id] = str(_status)` → `return`. The `return` precedes both `self._pending.pop(query_id, None)` (`:1755`) and `future.set_result(message)` (`:1766`), so the paused frame is recorded and never handed to the waiter.
- `tools/workspace/worker_runtime_process.py:130` — `PAUSE_REPLY_STATUSES = ("pause", "paused")`. `:121` — `PAUSE_WHILE_IN_FLIGHT_QUERY = PAUSE_HOLD`, the shipped policy (`PAUSE_ABANDON`/`PAUSE_HOLD` defined at `:106-107`).
- `tools/workspace/worker_runtime_process.py:1126-1129` — the HOLD promise: "Under ``PAUSE_HOLD`` the wait continues ... and its reply is returned unchanged when it arrives, so the caller gets what the paused child produced instead of a verdict about the wait." `:1147-1150` repeats it at the read site: "the reader recorded it instead of resolving the future, so the wait continues and a real answer can still win."
- `tools/workspace/worker_runtime_process.py:1109` (`def _await_reply_or_pause`) and `:1143-1188` — under HOLD an observed pause only sets `pause_observed` (`:1151-1152`); the sole non-abandoning exit is `return future.result(timeout=min(remaining, DISPATCH_PAUSE_POLL_SECONDS))` (`:1175-1177`, `DISPATCH_PAUSE_POLL_SECONDS = 0.1` at `:103`). Control reaches `if remaining <= 0:` (`:1159`) and raises `WorkerQueryPaused(..., reply=_terminal_reply(query_id, "pause"))` (`:1160-1172`) — a synthetic reply, never the child's.
- `tools/workspace/worker_thread.py:6418-6422` — the discarded artefact, named: `self._emit_reply(json.dumps({"content": reply, "status": "paused", "query_id": self._current_query_id}))`. `reply` is the worker's own text. `:6402-6409` additionally persists it: `_registry.terminalize(self._current_query_id, status="paused", envelope={"content": reply, "status": "paused"}, ...)`.
- `tools/workspace/worker_runtime_main.py:754-775` (`_envelope_from_reply`, driven by `pump_query` at `:725-752`) — the child forwards that frame unchanged, so both `status` and `content` arrive intact.
- Budget arithmetic, read: `tools/workspace/worker_thread.py:10234-10237` — `wait = _worker_query_wait_timeout(getattr(thread, "_timeout_seconds", None), fallback=DEFAULT_REQUEST_SECONDS)`; `tools/workspace/worker_timeout.py:99` — `return float(budget.effective) + QUERY_WAIT_GRACE_SECONDS` (`:93-96`: a budget whose `requested` is `None` returns `budget.effective` with no grace); `agent/config/defaults.py:37` — `QUERY_WAIT_GRACE_SECONDS = 60`; `thoughtmachine/timebudget.py:67` — `DECLARED_CEILING = 600`; `:79` — `DEFAULT_REQUEST_SECONDS = SOFT_BUDGET_FALLBACK_SECONDS` (the single 300 in the tree, per `:35-37`).
- That `wait` is what blocks: `tools/workspace/worker_thread.py:10429-10431` — `response = deliver_query_to_worker(thread, delivered_query, timeout=wait)` → `:2348` — `return handle.dispatch_query(str(query), timeout=timeout)` → `tools/workspace/worker_runtime.py:1387-1389` → `tools/workspace/worker_runtime_process.py:1030` — `reply = self._await_reply_or_pause(future, query_id, timeout)`.
- The refusal, in the handler's own words: `tools/workspace/worker_thread.py:10465-10467` — "nothing may be reported as its answer: an envelope that carried a response here would tell the caller a paused worker's half-finished turn had succeeded"; `:10485-10507` — it returns `{"error": ..., "status": "paused", "partial": _partial_evidence(thread)}`, with no `response` key.

*Anchor note (by design):* the anchors above describe the PRE-FIX code — the early `return` in `_route` and the pause row of `_result_or_verdict` no longer exist in that form.

**Consequence (measured).** The caller of the `worker` tool is blocked for `effective + 60` seconds by a pause whose entire purpose is to stop work now, and is then handed "query … was paused in the worker: the reply carries 'paused'" (`:1078-1080`) instead of the answer the worker had already written. Both exits drop that answer — the dispatch refuses to report it (`:10465-10467`) and the router never resolved the future with it (`:1752-1754`) — although the text survives in the emitted frame's `content` and in the job registry's `envelope`. Measured blocking interval: 481.05 s against a 420 s request; 481.05 − 480 = 1.05 s of dispatch overhead around the wait.

**Reachability.** Any operator pause landing while a synchronous `worker` query is in flight in process mode. Reproduced live: the 481.05 s interval is a measurement, and the 480 s budget it matches is read from the constants above.

**NOT MEASURED — residual.** The 1.05 s above the budget is the aggregate of thread and registration overhead; it was not broken down. Whether the child's paused frame arrived before or after the deadline is unmeasured and does not change the verdict — the future is not resolved by it either way. Adjacent and NOT part of this claim: `wait` is derived from the THREAD's `_timeout_seconds` (`:10234-10237`) while the per-call budget is resolved separately for the envelope (`:10380-10385`), so a per-call `timeout_seconds` can be recorded without affecting the wait. No test was run; the HOLD branch was read, not exercised.

---

## D5 — The pause notice is written into a worker's context and reaches no operator

**Status:** open, unowned.

D5's premise has partly moved — D4 no longer refuses the paused reply (it is now delivered; see D4's `Status:` line) — but the D5 claim itself stands: nothing operator-visible carries the pause notice text.

**Claim.** A paused worker is told — in its own conversation, as a system notice — that it was paused, that tool calls are refused, and that it must conclude with Respond. Nothing carries that instruction to the operator: the only pause-side event published *about a worker* is `worker_paused`, whose payload is five keys (status, worker_name, session_id, current_context_tokens, max_context_tokens) and holds no text, and the one frame that does carry the worker's own concluding text is the paused reply that D4's dispatch refuses to report. The operator therefore sees a status chip and token counts — never the instruction their worker was given, nor the answer written under it.

**Anchors (MEASURED).**
- `agent/core/agent.py:1549` — `def _apply_pause_reading_mode(self, tool_calls=None)`. `:1572-1573` — the gate `if getattr(self.state, 'restriction_reason', None) != 'pause': return`. `:1574` — `if not self._pause_nudge_sent and tool_calls:`. `:1575-1585` — the notice: `make_system_notice('You were paused by the user. Do not start new work and do not call tools — tool calls are refused. … then reply with Respond. The session stays paused until it is resumed.', kind='pause_nudge', pause_nudge=True)`. `:1586-1587` — buffered into `self._pending_warnings`, `self._pause_nudge_sent = True`.
- `agent/core/message.py:48-54` — `make_system_notice` builds `[System Notice: <text>]` with `role='user'`: a conversation row the model reads, not an event any observer sees.
- `agent/core/agent.py:2278` (after-LLM checkpoint) and `:2429-2432` (after-turn checkpoint — `for warning in self._pending_warnings: self._add_to_conversation(warning)`, then `.clear()`) — both flush sites put the notice in the CONVERSATION only.
- The worker runs this same `Agent` class, so the notice is produced by the ordinary agent loop inside the child: there is no worker-specific producer that would publish a second copy.
- `tools/workspace/worker_thread.py:5434-5440`, `:6058-6064`, `:6356-6362` — the three `self._publish_event('worker_paused', {...})` sites. Every payload is exactly `{'status': 'paused', 'worker_name': ..., 'session_id': ..., 'current_context_tokens': ..., 'max_context_tokens': ...}`; no key can carry text.
- `tools/workspace/worker_thread.py:6418-6422` — the only frame carrying the worker's text (`content`) is the paused reply, and the synchronous dispatch refuses to report it (`:10465-10467`, D4).
- `tools/workspace/worker_thread.py:10278-10279` — the comment on the same path: "The reporter closes the job record when the child answers -- its WORKER_* events stay in the child's interpreter."

**Consequence (measured).** Pause a worker mid-turn and the operator's whole visible record of it is `worker_paused` plus token counts. The sentence "You were paused by the user. Do not start new work and do not call tools — tool calls are refused." exists only inside the child's context; the same is true of the answer the child then wrote under it (D4). A user asking "what was my worker told, and what did it say back" has no operator-visible source for either.

**Reachability.** Any pause of a worker mid-turn, i.e. the ordinary operator pause. The notice fires only when `tool_calls` is non-empty (the `:1574` guard, which is D3's defect on the main-agent side and applies unchanged here), so a text-only turn produces not even the internal notice — the invisibility is total in that case.

**NOT MEASURED — residual.** The claim is scoped to the three `worker_paused` publish sites and to the paused reply envelope; every event a child can emit was not exhaustively enumerated. The frontend rendering of `worker_paused` was not read in this pass — the entry stands on what the payload does and does not carry. Nothing was run.

---

## D6 — An interrupted exec reports "NOT killed" as a constant, even when a receipt proves it was

**Status:** fixed in b202751d on branch fix/exec-interrupt-receipt (PR #594, pending merge); the tool now copies the kill receipt through unfiltered and uses the manager's verdict, with the old constant only as the no-verdict fallback.

**Claim.** On a pause (or cancel) during `ContainerExecTool`, the manager abandons the wait, kills the exec through the token the wrapper recorded, attaches the kill receipt to the payload, and states in `note` which of two verdicts the receipt supports — killed, or attempted-and-not-confirmed. `ContainerExecTool` then rebuilds that payload field by field and copies neither `kill` nor `note`, substituting one hardcoded sentence: "The process inside the container was NOT killed and may still be running." The sentence is not a measurement of the container; it is a constant, and in the killed case it contradicts the evidence computed one frame below it.

**Anchors (MEASURED).**
- `tools/container_control.py:381` — `def execute(self)`; `:382` — `start_time = time.time()`; `:385-391` — `result = manager.exec(...)`; `:395` — `if isinstance(result, dict) and result.get("status") == "interrupted":`; `:396-412` — `return self._respond(False, status="interrupted", interrupted=True, exit_code=None, reason=result.get("reason"), stdout=..., stderr=..., command=self.command, duration=time.time() - start_time, timed_out=False, error=("Turn was cancelled while waiting for the command. The process inside the container was NOT killed and may still be running."))`. Those keyword arguments are the ENTIRE returned payload: no `kill`, no `note`, no `elapsed`, no `exec`, no `container_id`.
- `infra/container_manager.py:2855-2877` — `_interrupted_payload(reason, note, kill=None)` builds `status/interrupted/reason/exec/container_id/command/elapsed/exit_code/stdout/stderr/note`, then `if kill is not None: payload["kill"] = kill` (`:2875-2876`). Its docstring: "``kill`` is attached ONLY when a kill was actually attempted, so a caller can tell 'there was no handle' from 'the handle survived' by the key's ABSENCE rather than by reading a null."
- `infra/container_manager.py:2840-2853` — `_kill_verdict(receipt)`: `if receipt.get("killed")` → "The command WAS killed inside the container (method=..., pid=...); the 'kill' receipt on this result carries the evidence."; otherwise "The kill was ATTEMPTED and death was NOT confirmed (...)".
- `infra/container_manager.py:2879-2908` — `_interrupt(reason, headline)`: with no `exec_token`, a payload whose note says "The process inside the container was NOT killed: this exec carries no killable handle" (`:2881-2887`); otherwise `receipt = _kill_exec()` (`:2888`), a best-effort `publish_exec_interrupt(receipt, ...)` (`:2894-2901`), and `_interrupted_payload(reason, f"{headline} {_kill_verdict(receipt)}", kill=receipt)` (`:2904-2908`).
- `infra/container_manager.py:2912-2935` — the wait loop that reaches it: `if _is_interrupted(): return _interrupt(_interrupt_reason(), "Stopped WAITING because the turn was cancelled.")` (`:2916-2923`) and, for a pause, `if _pause_requested(): return _interrupt("paused", "Stopped WAITING because the worker was paused.")` (`:2924-2935`) — the comment at `:2930-2931`: "KILL the process, because a pause that cannot stop the work is a control degrading into a different control."
- `infra/container_manager.py:144` — `_KILL_EXEC_WAIT_SECONDS = _TERM_GRACE_SECONDS + _KILL_DEADLINE_SECONDS + 2.0`, = 9.0 s per the comment at `:133-135`.
- `tools/container_control.py:405` — `duration=time.time() - start_time`: the `duration` a caller reads is the TOOL's own clock (manager construction + container lookup + exec + kill), not a kill deadline and not a budget.
- The twin: `tools/docker_code_runner.py:479-483` — `DockerCodeRunner` returns the identical sentence. Two tools, one hardcoded verdict, no per-call evidence: the wording is copied prose, not an observation.

**Consequence (measured).** A `ContainerExecTool` interrupted by a pause reports "the process inside the container was NOT killed and may still be running" whether or not a kill ran and whether or not it succeeded. In the killed case the payload the manager had already assembled says the opposite, and the receipt that would settle it — the key whose ABSENCE the manager documents as the "no handle" signal — was dropped one frame above the tool boundary. Neither the model nor the operator can tell the two cases apart from the tool result.

**Reachability.** Any pause or cancel while a `ContainerExecTool` call is waiting. The measurement that produced the string was an operator pause during a foreground `sleep 120`, i.e. the pause branch at `:2924-2935`.

**NOT MEASURED — residual.** The measured run used a FOREGROUND `sleep 120` and never captured `$!`, so there is no in-container observation — no pid record, no post-pause process table — saying whether the kill terminated anything, and roughly eight minutes passed before anything read the container. The receipt that would have answered it is exactly what `:396-412` discards. Closing it needs `sleep 900 & echo $!`, a pause, and a read of the payload at the manager layer; on the caller's side the same receipt is liftable from `tools.cancellation.take_exec_interrupt` into `partial.kill` at `tools/workspace/worker_thread.py:2314-2324` — thread mode only, since `tools/cancellation.py:140-144` records that a cross-process worker's receipt "lives in the child" and the supervisor reads nothing.

