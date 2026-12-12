# Ticket — the hub's `state_changed` relay is dead code (`is_running` never reaches the store)

**Status:** open, recorded not fixed.
**Kind:** honesty ticket. No behaviour change: nothing in this document alters runtime code.
**Severity:** silent. No crash, no error frame, no console noise — an affordance is simply
never offered.

## 1. What the frontend claims

`web_ui/frontend/src/App.jsx:560-586` (the hub socket's message switch):

```jsx
      case 'state_changed': {
        // Hub-relayed session runtime state (IDLE/RUNNING/PAUSING/PAUSED/
        // WAITING_FOR_USER). The hub broadcasts state_changed for sessions, so
        // the tab strip shows live status even while no SessionTab is mounted
        // (e.g. on the workspace route). SessionTab's own WebSocket also
        // delivers state_changed — store writes are idempotent, so a duplicate
        // is harmless.
        const sid = msg.session_id
        if (!sid) break
        ...
        const st = useStore.getState()
        st.receiveStateChanged(sid, state)
        st.setTabRunningState(sid, state)
        // The backend's only activity signal: `is_running` says the controller
        // is busy even when `state` does not (blocked inside a worker dispatch).
        if (typeof msg.is_running === 'boolean') st.setTabIsRunning(sid, msg.is_running)
        ...
        break
      }
```

The branch is guarded by `msg.session_id`. **No backend producer ever puts a
`session_id` on a `state_changed` frame**, so `if (!sid) break` fires on every
`state_changed` that reaches the hub socket, and the six store writes underneath are
unreachable.

## 2. Producer evidence

**Every `state_changed` frame in the backend is built without a session id.** Grep of the
whole repository (`*.py`) for the frame type yields exactly two producers —
`web_ui/backend/bridge.py` and `web_ui/backend/server.py` — plus the protocol doc and the
integration spec.

The reason is structural, not an oversight in one call site: `EventForwarder.broadcast`
discards its session argument and stamps the callback with nothing but type + data.

`web_ui/backend/event_forwarder.py:89-104`:

```python
    def broadcast(
        self,
        _session_id: str,
        event_type: str,
        data: Dict[str, Any],
    ) -> None:
        """Broadcast an event to every registered callback."""
        for cb in list(self._callbacks.values()):
            if cb is not None:
                try:
                    cb({"type": event_type, **data})
```

`_session_id` is underscored and unused. The frame a socket receives is literally
`{"type": event_type, **data}`.

The seven `state_changed` call sites, all of them objecting only `state` / `is_running`
(and `stop_reason` once):

| file:line | payload |
| --- | --- |
| `bridge.py:3645-3648` (session close) | `{"state": "IDLE", "is_running": False}` |
| `bridge.py:4070-4073` (`execution_state_change`) | `{"state": frontend_state, "is_running": _is_busy}` |
| `bridge.py:4222-4225` (`response_type == 'question'`) | `{"state": "WAITING_FOR_USER", "is_running": _is_busy}` |
| `bridge.py:4227-4230` (`session_stop`, no reason) | `{"state": "IDLE", "is_running": _is_busy}` |
| `bridge.py:4261-4265` (`session_stop` with reason) | `{"state": ..., "is_running": _is_busy, "stop_reason": stop_reason}` |
| `bridge.py:4280-4283` (tail stop reason) | `{"state": ..., "is_running": _is_busy}` |
| `bridge.py:4371-4374` (thread finished) | `{"state": "IDLE", "is_running": False}` |

Plus the one direct send on the session websocket,
`web_ui/backend/server.py:3963-3971`:

```python
                        await ws.send_json({
                            "type": "session_closed",
                            "session_id": session_id,
                        })
                        await ws.send_json({
                            "type": "state_changed",
                            "state": "IDLE",
                            "is_running": False,
                        })
```

Note what that pair shows: the very same code knows how to stamp `session_id` — it does so
on `session_closed` on the line above — and deliberately does not on `state_changed`.

The protocol block agrees. `web_ui/backend/server.py:76`:

```
    state_changed       { "type": "state_changed",       "state": "IDLE|RUNNING|PAUSED|WAITING_FOR_USER", "is_running": bool }
```

as does the integration spec that pins the wire contract,
`tests/integration/test_state_transitions.py:17-65` — every payload spelled out there is
`state_changed {"state": ..., "is_running": ...}`.

**The hub socket has no independent source either.** `App.jsx` opens the same `/ws`
endpoint as every session tab (`server.py:1984`, and each connection builds its own
`WebAgentBridge` whose `event_callback` is registered on that bridge's forwarder via
`bridge.py:1986-1993`). The hub connection only ever sends `list_sessions`; it never loads
a session, so its bridge never emits `state_changed` at all. `state_changed` arrives on the
socket that has the session loaded — the SessionTab socket — and even there it is
anonymous.

## 3. Consequence chain

1. `st.setTabIsRunning(sid, ...)` has exactly **one** production caller in the whole
   frontend: `App.jsx:581`, inside the dead branch (grep of `setTabIsRunning` over
   `web_ui/frontend/src`, tests excluded).
2. `useStore.tabIsRunning` (`useStore.js:230`, written only by `setTabIsRunning`,
   `useStore.js:269-270`) therefore stays an empty object for the life of the app.
3. `QueryBar.jsx:169` reads `s.tabIsRunning[sessionId]` → always `undefined`;
   `QueryBar.jsx:212` `const busy = tabIsRunning === true` → **always false**.
4. `busy` is the only input that carries the backend's "controller is busy" signal into
   the bar. With it pinned to `false`, every busy-aware control falls back to the
   state-string-only path:
   - `QueryBar.jsx:502` `isBusy || busy` → Pause is offered only when the state string
     already says `RUNNING`;
   - `QueryBar.jsx:518` `disabled={isConnecting || (isIdle && !busy)}` → Stop is disabled
     whenever the state string says IDLE;
   - `QueryBar.jsx:521` `isPaused && !pausePending && !busy` → the "still busy" guard on
     Resume never binds;
   - `QueryBar.jsx:434` `(isIdle || isWaiting || isPaused) && !busy && !pausePending` →
     the Enter-to-send guard never binds.
5. **Net effect:** while the controller is busy but the state string still reads IDLE
   (blocked inside a worker dispatch), the bar renders an enabled ▶ Run and a disabled
   Stop, and never the ⏸ Pause the code comment at `QueryBar.jsx:493-497` promises as
   "the truthful control and the only escape". The operator is not offered the interrupt
   and has no way to know it was ever supposed to exist. Nothing *looks* broken, which is
   exactly why this has survived.

Secondary note on the same slice: `useStore.removeSession` (`useStore.js:314-342`) purges
every per-session slice listed in its comment but not `tabIsRunning` — a latent orphan,
harmless today only because the slice is always empty.

## 4. Tests that were green on a frame the backend never sends

`web_ui/frontend/src/components/__tests__/SessionTabHubStatus.test.jsx` renders the real
`App` and drives its hub socket with `hub.receive({ type: 'state_changed', ...payload })`,
where every payload is `{ session_id: 'sess-1', state, is_running }`
(`sendStateChanged`, lines 133-135). That frame shape does not exist in production. All
five `it` blocks of the describe at lines 180-313 depend on it — including
`'state_changed without session_id or state is silently ignored'`, which pins the negative
side of the very guard that makes the positive side unreachable (in reality *no* frame
carries a session id, so the strip would simply never leave idle).

Action taken: the describe is now `describe.skip(...)` and each `it` title is prefixed
`FIXME(dead-hub-relay): `, with a comment block above it pointing here. The blocks are kept
in place, not deleted — they are the specification of what the relay *would* do if a
producer existed.

`web_ui/frontend/src/components/__tests__/QueryBar.ui_truth.test.jsx:191-215` needed a
different call. Those two blocks (`'a busy controller (is_running true) withdraws Run'`,
`'IDLE + busy controller still offers an interrupt (Pause, not Run) and keeps Stop live'`)
send the *realistic* frame — `{ type: 'state_changed', state: 'IDLE', is_running: false }`,
no session id — and then write the store directly
(`useStore.getState().setTabIsRunning('sess-1', true)`) because the hub is not mounted in
that harness. They are not asserting the impossible frame; they are pinning QueryBar's
rendering contract for the case where the store *is* written. They are left enabled, with a
comment recording that today nothing in production writes that slice — skipping them would
delete the only pin on the behaviour resolution (b) below would revive.

## 5. Two ways out

**(a) Delete the relay and the slice it feeds.** Remove the `case 'state_changed'` branch
from `App.jsx` (lines 560-586), `tabIsRunning` + `setTabIsRunning` from `useStore.js`
(230, 269-270), and `busy` + the four guards that read it from `QueryBar.jsx` (212, 434,
502, 518, 521). Delete the annotated describe in `SessionTabHubStatus.test.jsx` and the
direct store writes in `QueryBar.ui_truth.test.jsx:191-215`. Cheap, contained, entirely
frontend, and it makes the code tell the truth about what the bar can do.
*Cost:* the "interrupt while the controller is busy" capability is dropped for good; the
bar's stated contract (`QueryBar.jsx:9-22`) is rewritten to match.

**(b) Keep the relay and make a producer exist.** Teach the backend to emit
`state_changed` carrying `session_id` — either by stamping it in the seven `bridge.py` call
sites, by giving `EventForwarder.broadcast` a real (non-underscored) session argument, or
by having the frontend derive session identity from a per-session socket URL instead of the
payload. This is a backend protocol decision: it changes a documented wire shape
(`server.py:76`) and every consumer of it. Not decided here, and not a frontend ticket.

The annotations landed with this ticket keep both doors open: (a) is a deletion, and (b)
un-skips a describe that is already written.

## 6. Explicitly out of scope

This ticket does **not** implement the missing pause-while-busy affordance, does not touch
the backend protocol, and changes no runtime behaviour. It records that the affordance is
unreachable today, and stops the test suite from asserting that it works.
