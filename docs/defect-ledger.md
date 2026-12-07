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

