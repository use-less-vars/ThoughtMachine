# ticket: `ui/worker-approval-prompt-dropped`

**Filed:** 2026-12-12 (live-view / observe-only arc)
**Status:** filed, not started
**Severity:** high — a worker that hits an ask-gated tool can never be approved. The prompt is dropped
at the bridge and the worker event adapter has no case for it, so the turn stalls silently in both
paths and the operator is shown `Unknown event: security_prompt`.

## Symptom

An approval prompt is interactive only for the main session. When a worker thread raises one, two
independent things go wrong. In the bridge, a `security_prompt` whose `session_id` does not match the
bridge's own session is dropped with a debug log and a bare `return` — before the event dict is built,
so nothing reaches the UI at all. In the frontend, the worker event adapter has 25 case labels and not
one of them is `security_prompt`; if the event *does* arrive on the worker stream it falls into the
default branch and renders as a system bubble reading `Unknown event: security_prompt` — visible, but
not answerable. `SecurityDialog` already exists and already knows how to answer a prompt; the worker
path just never gets there.

## Evidence

The drop, `web_ui/backend/bridge.py:871` `def _security_prompt_handler(event: SecurityPromptEvent) -> None:`,
guard at `:876-883`:

```python
if data.get('session_id') != self._session_id:
    # DEBUG log: 'Ignoring security prompt for different session'
    return
```

The `return` precedes the `event_dict` construction at `:885-897`, which is the code that would have
stamped `'session_id': data.get('session_id', self._session_id)` onto the emitted event. So the
mismatch is decided once, early, and is unrecoverable downstream — there is no second chance to
attribute the prompt.

The event itself always carries a session id: `agent/events.py:387-397`, `SecurityPromptEvent`'s data
validator requires `['request_id','agent_id','tool_name','capabilities','arguments','session_id']` and
raises `ValueError` otherwise. **Which** session id a worker thread stamps into it was not read in this
pass (`worker_thread.py` unread) — **unverified**.

The frontend guard, `web_ui/frontend/src/components/SessionTab.jsx:1198-1202` (`case 'security_prompt':`):

```jsx
if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
  console.warn('[SessionTab] security_prompt for different session, ignoring:', msg.session_id)
  break
}
```

The happy path immediately below it, `:1205-1211`, is `setSecurityPrompt({ request_id, tool_name,
capabilities, arguments, description })`, and the dialog is mounted unconditionally on that state at
`:1636-1642` (`{securityPrompt && (<SecurityDialog prompt={securityPrompt} sendCommand={sendCommand}
onDismiss={() => setSecurityPrompt(null)} />)}`). `SecurityDialog` (`components/SecurityDialog.jsx:61`)
answers with `sendCommand('security_response', { request_id: prompt.request_id, approved: true, remember })`
then `onDismiss()` (`:64-71`). So the *answering* half of the feature is complete and reachable from
exactly one call site.

The worker stream has no case for it: `components/chat/adaptWorkerEvent.js:227` (entry), `:231`
(`switch (evt.event)`), 25 case labels — `user_message` (`:233`), `query` (`:257`), `final_response`
(`:261`), `worker_message` (`:263`), `assistant_message` (`:265`), `tool_call` (`:279`),
`tool_call_start` (`:303`), `tool_result` (`:323`), `system_notification` (`:357`), `context_updated`
(`:388`), `tokens_updated` (`:396`), `token_recovery` (`:401`), `started` (`:412`), `completed`
(`:420`), `stopped` (`:433`), `paused` (`:442`), `worker_paused` (`:443`), `resumed` (`:452`),
`worker_resumed` (`:453`), `error` (`:463`), `worker_spawned` (`:481`), `worker_status` (`:494`),
`worker_completed` (`:511`), `worker_error` (`:524`), `worker_partial_result` (`:538`) — none
security- or approval-related. The default branch, `:554-561`, builds a *visible* system notification:

```jsx
default: return { _id: eventId(evt), role: 'system',
  content: `${UNKNOWN_EVENT_TEXT}${evt.event}`, is_system_notification: true }
```

with `:21` `const UNKNOWN_EVENT_TEXT = 'Unknown event: '`. A grep for `security|approval|approved`
across the nine files in `src/components/chat/` returns **no matches** — the worker chat layer has no
concept of an approval at all.

## Impact

- A worker whose tool hits an ask gate has no approve/deny path. The safest reading is the backend one:
  the prompt is dropped, the worker waits, and it dies of its hard timeout
  (`ticket-bug-worker-hard-timeout`) with no operator-visible cause. The observable symptom is "the
  worker just stopped", attributed after the fact to a timeout.
- If it survives the bridge, the operator sees `Unknown event: security_prompt` in the worker
  transcript — a message that names the mechanism but offers no button. This is worse than silence for
  triage: it looks like a frontend rendering bug, not a missing feature.
- `remember` can never be set for a worker, so even a manually-driven worker re-prompts forever on any
  path that does reach a prompt.
- The drop is *deliberately* fail-closed (cross-session prompts must not surface in the wrong session),
  which means there is currently no safe place to put the fix: removing the guard without an owner
  field would leak prompts across sessions.

## Proposed fix

1. Decide the worker prompt contract first: a worker-raised prompt must be attributable — either stamp
   the parent UI session id (so the existing `SessionTab` guard admits it and `SecurityDialog` renders
   it, tagged with the worker name) or carry an explicit `worker_id` that the UI routes to a
   worker-scoped dialog.
2. Then, and only then, relax `bridge.py:876-883` to keep the guard for genuinely foreign sessions but
   forward prompts whose `worker_id`/parent session the bridge owns.
3. Add a `security_prompt` case to `adaptWorkerEvent.js` mapping onto the same
   `{ request_id, tool_name, capabilities, arguments, description }` descriptor `SessionTab.jsx:1205-1211`
   builds, so the worker path and the session path share one dialog rather than two.
4. Test: a worker tool call on an ask-gated capability surfaces an answerable prompt, and approving it
   resumes the worker.

## Why not now

The fix's shape depends on a decision this pass did not make: whether worker events belong to the parent
UI session or to a new worker-owned event stream. That question is the same one
`ticket-bug-session-workspace-attribution-unresolved` is holding open, and it is upstream of the bridge
guard — so patching `adaptWorkerEvent.js` alone would produce a dialog for a prompt that the bridge
still drops, i.e. a false-fix. Additionally the exact `session_id` a worker thread stamps
(`worker_thread.py`) is unverified here; the guard may be firing for a reason that a `worker_id` field
does not solve. Filed rather than fixed.
