# Nervous-system audit — 2026-12-09

Transport and signalling planes of the workspace server: what an event produced inside the
Python process guarantees on its way to a browser tab, a worker or a file, and where
`docs/DESIGN_NERVOUS_SYSTEM.md` (NS) and `docs/DESIGN_INNER_SIGNALLING.md` (IS) overstate it.

Companion: `docs/audit-core-injection-2026-12-09.md` (36,677 B, 364 newlines, 106 rows, 0
banned words, sections a–j) owns the notice plane and core injection — not restated here.

---

## a. Scope and method

**Measured.** `grep -n` for named symbols (`threading.Event`, `self.status =`, `pop(0)`,
`_drain_helper`, `run_coroutine_threadsafe`, `except Exception`, `_live_bridges`,
`read_session_permissions`, each poll interval), plus line-window reads around every hit: the
enclosing function and its callers.

**Not measured.** No runtime probe was executed — no server started, no socket opened, no worker
launched, no fault injected. Every statement about run-time behaviour is an inference from code
read and is marked `(inferred)`; unmarked statements carrying `file:line` are readings of the
text on disk. Code proves what *can* happen: which branch catches `Exception`, which map is
never pruned, which value is written without a counter. It proves nothing about which branch a
deployment reaches, or how often.

**Known gap.** Six items were batched for one read and the file tools were disabled by the
context gate before the batch ran; they stay unresolved in section h (the unconditional-accepted
route, the ACK timeout bound, one pause-latch citation, the notice-plane ledger half,
control-ledger cross-process append safety, any test gating free text). Two further items are
runtime probes that reading cannot close.

**Verdicts.** FACT — claim matches code, cited root resolves. FALSE — contradicts code.
STALE-ANCHOR — true, but the cited line now holds other code. UNMEASURED — deciding read absent.

---

## b. Executive verdict

- The push path is one synchronous chain with no queue: `agent/events.py:595-609` →
  `web_ui/backend/event_forwarder.py:89-101` → `web_ui/backend/server.py:2054-2080` → `web_ui/backend/server.py:2037-2048`. No back-pressure.
- Every stage swallows its own failure: `web_ui/backend/server.py:2043-2046`, `web_ui/backend/event_forwarder.py:100-101`,
  `agent/events.py:603-609`.
- No frame carries a sequence number and `web_ui/frontend/src/components/SessionTab.jsx:480-487` has no reorder buffer; order
  rests on `run_coroutine_threadsafe` FIFO (`web_ui/backend/server.py:2070`) plus a patch at `web_ui/backend/server.py:553-554`.
- Worker-event replay caps at 100 and drops the oldest with no counter, no log
  (`web_ui/backend/bridge.py:2001-2002`) — loss there is structurally unobservable.
- The replay batch goes wholesale to the first registrant (`web_ui/backend/bridge.py:2014` empties the list in
  the same statement), so a second consumer gets nothing and nothing records it.
- The client reconnects forever (`web_ui/frontend/src/components/SessionTab.jsx:497-501`) while `web_ui/frontend/src/App.jsx:283` stops at five
  attempts: two policies, one socket.
- Replayed commands carry no request id (`web_ui/frontend/src/components/SessionTab.jsx:390`) and no server-side dedup exists.
- Turn durability is bounded by a 30 s sleep (`web_ui/backend/server.py:1223`, `:1292`), stated at
  `web_ui/backend/server.py:1218-1222`; the atomic store does not `fsync` (`session/store.py:82-101`).
- One status field, three spellings: `self.status = "detached"` (`tools/workspace/worker_thread.py:5807`,
  `:6439`, `:6756`) against payload `'status': 'paused'` (`:6442`, `:6759`).
- The leak rule (NS:109-111) demands a terminal fate per event while four of nine planes have no
  field to store one (`agent/events.py:595-609`, `web_ui/backend/server.py:2043-2046`, `web_ui/backend/bridge.py:698`) — section g.
- The doc's four-fate vocabulary (NS:104-107) is already violated by a sixth spelling, `"noop"`,
  at `web_ui/backend/bridge.py:658`.
- Permission enforcement keeps its word — re-read per call at `security/security_gate.py:1113`, ceiling
  `:1114` — while its notify leg discards its own result (`web_ui/backend/session_routes.py:509-542`, `:535`).

---

## c. What this system actually guarantees

Read this alone if you operate the system. One row per plane: the promise in plain English, the
code that proves it, the bill when it breaks.

| # | Plane | Guarantee in plain English | Proof (file:line) | Cost when it fails |
|---|---|---|---|---|
| 1 | Event bus | A subscriber registered at publish time is called on the publisher's thread before `publish` returns — unless it throws, then it is skipped and the others still run. | `agent/events.py:571-577`, `:595-609` | Publisher pays subscriber latency; a throwing subscriber silently stops receiving that event class. |
| 2 | Bridge → WebSocket | Frames reach a live socket in submission order; a broken socket is marked closed, not retried. | `web_ui/backend/bridge.py:707`, `web_ui/backend/event_forwarder.py:89-101`, `web_ui/backend/server.py:2054-2080`, `:2037-2048` | Frames in flight at disconnect are lost unrecorded; order is a runtime property plus a patched private method (`web_ui/backend/server.py:553-554`). |
| 3 | Worker-event replay | Up to 100 events buffered with no client attached replay to the next client that attaches. | `web_ui/backend/bridge.py:712-714`, `:1992-2002`, `:2004-2020` | Past 100 the oldest drop silently; only the first registrant receives the batch. |
| 4 | Command queue / reconnect | A command typed while disconnected is held and replayed after the session loads; the tab reconnects indefinitely. | `web_ui/frontend/src/components/SessionTab.jsx:378-401`, `:417-436`, `:497-501`, `:404-409` | Replay is not idempotent: no request id (`:390`), no server dedup, so a command whose ack was lost runs again. |
| 5 | Session JSON | A session file is old content or new content; a partial write is never visible. | `session/store.py:82-101`, `:538-545`, `:1373-1388` | Atomicity, not durability — no `fsync`, so power loss can leave unwritten contents under the new name. |
| 6 | Periodic flush | Every open session is written at least every 30 s; one failure does not stop the others. | `web_ui/backend/server.py:1223`, `:1257-1281`, `:1284-1299`, `:1675-1680` | Everything between ticks is memory-only; `web_ui/backend/server.py:1218-1222` names SIGKILL as the loss condition; a dead loop shows as a WARNING. |
| 7 | Pause latch | A paused bridge stays paused until something clears the flag. | `web_ui/backend/bridge.py:698` | One bit, no history, no ack — no record of who paused, when, or whether a worker observed it. |
| 8 | Control ledger | Pause, resume and outcomes are appended under a lock. | `agent/control_ledger.py:145-156`, `web_ui/backend/bridge.py:647-660`, `:2370-2376` | Records a mapped outcome (`"applied"` `:655-656`, `"noop"` `:657-658`); an auditor holding the documented fates cannot classify `"noop"`. |
| 9 | Polling loops | Eleven loops repair pushed state within one interval. | `web_ui/frontend/src/App.jsx:1323`, `web_ui/frontend/src/components/WorkerManagementPanel.jsx:869`, `web_ui/frontend/src/components/SessionSidebar.jsx:118`, `:151`, `web_ui/frontend/src/components/VaultHealthBanner.jsx:35`, `web_ui/frontend/src/components/RecordContainerPanel.jsx:454`, `web_ui/backend/server.py:1205`, `:1292`, `tools/workspace/worker_thread.py:6410`, `:11605`, `tools/workspace/worker_runtime.py:110`, `:1834`, `tools/workspace/worker_runtime_process.py:103`, `:973`, `:1196`, `tools/workspace/worker_stale_watchdog.py:166`, `:319`, `:603`, `tools/workspace/worker_bodies.py:101`, `tools/workspace/worker_execution.py:838`, `tools/workspace/worker_runtime_main.py:169`, `:237` | Polls are a second writer into the same client slices as the push channel (`web_ui/frontend/src/components/SessionTab.jsx:1215-1258`) — last writer wins, so stale data can overwrite fresh; between polls the UI states a fact already false. |

**Summary.** Planes 1, 2, 3 and 7 are lossy by construction: no fate field exists, so no loss on
them is reported. Planes 5 and 6 trade durability for atomicity and say so in prose. Plane 8
records outcomes in a word the documentation does not define. Plane 9's interval is the real
staleness budget of the product.

---

## d. Transport inventory

Producer → carrier → consumer per plane; where the carrier is process memory the plane cannot
survive a restart.

| # | Producer → carrier → consumer | Restart |
|---|---|---|
| 1 | `publish` caller (`agent/events.py:595`) → a call on the publisher's thread, `_subscribers` under one lock (`:571-577`) → registered callables | no |
| 2 | `broadcast` (`web_ui/backend/event_forwarder.py:89-101`, from `web_ui/backend/bridge.py:707`) → `run_coroutine_threadsafe` (`web_ui/backend/server.py:2070`) → `ws.send_json` (`:2042`) → `onmessage` (`web_ui/frontend/src/components/SessionTab.jsx:480-487`) | no |
| 3 | worker producers (`web_ui/backend/bridge.py:943`, `:1488`, `:1627`, `:1905`) → list capped at 100 (`:712-714`, `:1992-2002`) → next callback (`:1986`, `:2014`) | no |
| 4 | keystroke → `sendCommand` (`web_ui/frontend/src/components/SessionTab.jsx:378-401`) → `pendingCommands` in React state (`:417-436`) → server handler | no |
| 5 | store writers → `.tmp` + `os.replace` (`session/store.py:82-101`) under `FileLock` (`:538-545`) → file readers | atomicity yes, power loss no |
| 6 | `_periodic_session_flush_loop` (`web_ui/backend/server.py:1284-1299`) → memory until the tick, then plane 5 → session file | no |
| 7 | pause/resume paths (`web_ui/backend/bridge.py:647-660`, `:2370-2376`) → `threading.Event` bit (`:698`) → `is_set()` readers | no |
| 8 | same call sites → append-only ledger under `RLock` (`agent/control_ledger.py:145-156`) → auditors | yes (see h/5) |
| 9 | eleven timers → wall clock → the client slices of planes 2 and 3 | n/a |

**1 Event bus.** `publish` calls each subscriber synchronously on the publishing thread, list read
under one `threading.Lock` (`agent/events.py:571-577`, `:595-609`). Guarantee: ordered delivery per
publishing thread before `publish` returns. Failure: a throwing subscriber is logged ERROR and
skipped while the rest continue (`:603-604`, `:608-609`) — the publisher gets no signal, and a
slow subscriber is the publisher's latency: no queue, no timeout, no hand-off.

**2 Bridge to WebSocket.** `EventForwarder` is built with the bridge as owner and an event
callback (`web_ui/backend/bridge.py:707`); `broadcast` walks a snapshot of the callback dict
(`web_ui/backend/event_forwarder.py:89-101`); `event_callback` applies guards (`web_ui/backend/server.py:2062-2069`) and submits
`send_event` (`:2070`), which awaits `ws.send_json` (`:2042`) and turns four exception types into
`ws._closed = True` (`:2043-2046`). Failure: three swallows on one path —
`web_ui/backend/event_forwarder.py:100-101`, `web_ui/backend/server.py:2043-2046` (a flag nobody inspects), `web_ui/backend/bridge.py:1912-1916`
— and order rests on the `_drain_helper` patch at `web_ui/backend/server.py:553-554` (body `:536-556`).

**3 Worker-event replay buffer.** Producers buffer *before* the no-callback drop gate
(`web_ui/backend/bridge.py:943`, `:1488`, `:1627`, `:1905`; `:1627` skips `worker:tokens_updated` and
`worker:context_updated`); `_buffer_worker_event` appends then drops the oldest past the cap
(`:2001-2002`); `_flush_worker_event_buffer` (`:2004-2020`) hands the batch to the first
registrant. Failure: `pop(0)` increments no counter and logs nothing, and `:2014` replaces the
list with `[]` in the statement that returns it, so a second consumer gets an empty buffer with
no indication frames existed. Both losses are silent at both ends.

**4 Client command queue and reconnect.** `sendCommand` queues when the socket is not `OPEN` and
returns `'queued'` (`web_ui/frontend/src/components/SessionTab.jsx:378-401`, `:387`); `flushPendingCommands` replays and keeps
the queue if there is still no socket (`:417-436`); replay waits for `session_loaded` under
`PENDING_REPLAY_SAFETY_MS = 3000` (`:69`, `:404-409`); reconnect is `1000 + random()*3000`
forever (`:497-501`). Failure: no request identity — envelope `{command, ...payload}` (`:390`),
no server dedup — so a command that arrived and lost its ack executes twice (inferred from
envelope shape), or the replay is refused as `continue_failed` (`web_ui/frontend/src/components/QueryBar.jsx:95-100`).
`web_ui/frontend/src/App.jsx:283` stops after five attempts (`:333-345`); `web_ui/frontend/src/components/SessionTab.jsx:497-501` never stops.

**5 Session JSON.** `_atomic_write_json` writes `.tmp` beside the target (`session/store.py:92`),
dumps (`:96`), `os.replace` (`:97`), unlinking on failure (`:98-101`); metadata takes a `FileLock`
on a different path (`:343-344`); read→mutate→replace runs under one `FileLock` (`:538-545`);
`save_open_sessions` is atomic on the same helper (`:1373-1388`). Failure: no `fsync` on the path —
`web_ui/backend/server.py:1218-1222` names the power-loss weakness. The window between a turn and its write is
plane 6's.

**6 Periodic session flush.** The loop (`web_ui/backend/server.py:1284-1299`) wakes every
`_SESSION_FLUSH_INTERVAL_S = 30.0` (`:1223`) and calls `_flush_sessions_once` (`:1257-1281`: prune
`:1267-1268`, invariant prose `:1259-1264`, isolation `:1276-1280`), registered as `session-flush`
(`:1675-1680`). Failure: the guard at `:1292-1299` turns the loop's exceptions into a WARNING;
nothing restarts a dead loop, and between ticks a turn exists only in memory.

**7 Pause latch.** Set on pause, cleared on resume (`web_ui/backend/bridge.py:647-660`, `:2370-2376`); carrier is
`self._paused_event = threading.Event()` created cleared (`:698`). Guarantee: the flag holds until
cleared, and nothing more. Failure: one bit with no history and no acknowledgement; a pause set
with no worker present is inherited by the next worker and filed by plane 8 under the undefined
word `"noop"` (`:658`).

**8 Control ledger.** `_record_pause_outcome` (`web_ui/backend/bridge.py:647-660`) and the resume record
(`:2370-2376`) call into `agent/control_ledger.py`, an `RLock` (`:146`) plus warn locks (`:150`,
`:156`) over an append-only file. Failure: the value is a mapping, not the raw outcome —
acknowledged → `"applied"` (`:655-656`), no live instance → `"noop"` (`:657-658`), else
`outcome.status` (`:659-660`). Cross-process safety is unmeasured (h/5).

**9 Polling loops.** Eleven timers write into the same client slices the push planes write
(`web_ui/frontend/src/components/SessionTab.jsx:1215-1258`): 3 s worker lists (`web_ui/frontend/src/components/WorkerManagementPanel.jsx:869`,
`web_ui/frontend/src/components/SessionSidebar.jsx:151`), 5 s containers (`web_ui/frontend/src/components/SessionSidebar.jsx:118`), 10 s health
(`web_ui/frontend/src/App.jsx:1323`) and containers (`web_ui/frontend/src/components/RecordContainerPanel.jsx:454`), 30 s vault health
(`web_ui/frontend/src/components/VaultHealthBanner.jsx:35`) and session flush (`web_ui/backend/server.py:1292`), plus server sweeps
(`web_ui/backend/server.py:1205`) and the worker loops. Failure: two writers to one slice with nothing
sequencing them (`(inferred)` — the order of two `setState` calls is fixed nowhere in
`web_ui/frontend/src/components/SessionTab.jsx:1215-1258`); during a reconnect the poll is the only writer.

---

## e. Guarantee reconciliation

| ID | Anchor | Claim | Verdict | Deciding evidence |
|---|---|---|---|---|
| D1 | NS:21 | Notice plane is "in-process queue + ledger" | FACT (queue); ledger half UNMEASURED | `tools/workspace/notice_delivery.py:155`, `:174`, `:291`, `:412`; ledger half awaits `:75-85` (h/4), owned by the sibling doc |
| D2 | NS:26 | EventBus durability "none — fire and forget" | FACT | `agent/events.py:571-577`, `:595-609`; the swallow at `:603-609` is an outcome the doc omits |
| D3 | NS:109-111 | Every dropped event "must be reported as one" | FALSE | Planes 1, 2, 3, 7 have no fate field (`agent/events.py:595-609`, `web_ui/backend/server.py:2043-2046`, `web_ui/backend/bridge.py:698`); NS:9 defines CONTRACT as "has an executing gate" and this sentence has none — INTENT filed as normative |
| D4 | NS:25 | Bridge events are a `threading.Event`, binary, no history | claim FACT, roots STALE-ANCHOR | Latch is `web_ui/backend/bridge.py:698`; cited `:2194` is `self._bind_session_id(session.session_id)` on disk; `:2245` UNMEASURED (h/3) |
| D5 | NS:166-173 | Routing rows, HYPOTHESIS expiring 2026-12-18; permission change "applied on drain" | FALSE, expiry past due | `web_ui/backend/session_routes.py:509-542`: result discarded `:535`, exception → WARNING `:536-541`, early return with no live tab `:526-527` |
| D6 | NS:206-207 | Payload has no free-text field; origin survives to the rendered marker | second half FALSE; gate UNMEASURED | `web_ui/backend/bridge.py:3588-3625` takes free text, `:3612-3614` returns `False` with no queue, retry or record; marker re-derived from content prefix `web_ui/backend/bridge.py:3116-3124` vs `agent/core/message.py:4-6`; gate → h/6 |
| D7 | IS:62 | Ledger records `outcome=applied` regardless of outcome | FALSE / STALE | `web_ui/backend/bridge.py:647-660`: acked → `"applied"` (`:655-656`), no-live → `"noop"` (`:657-658`), else `outcome.status` (`:659-660`); `:2271-2275` states the old defect in past tense |
| D8 | IS:63 | Route returns `{"status": "accepted"}` unconditionally | UNMEASURED | root `web_ui/backend/workspace_routes.py:1935-1939`; read did not execute (h/1) |
| D9 | IS:65 | `acked`/`ok` bounded by `ACK_TIMEOUT_SECONDS` | UNMEASURED | roots `tools/workspace/worker_runtime.py:1865-1877`, `tools/workspace/worker_runtime_process.py:1111-1113`; read did not execute (h/2) |
| D10 | IS:192 | Two planes, two guarantees (permissions) | FACT | `security/security_gate.py:1101-1114` re-reads per call (`:1113`), ceiling `:1114`; `session_id is None` gives the designed default `SessionPermissions()` (`:1111`), not deny-all |
| D11 | IS:192-200 | Enforcement plane is "the truth" | FACT for re-read; UNMEASURED for "only path" | `security/security_gate.py:1113-1114`; completeness is runtime probe h/8 |

**Reading.** Four claims are clean (D1 queue half, D2, D10, D11 first half), three are false as
written (D3, D5, D6 second half, D7), one is true with rotted citations (D4), three cannot be
judged (D1 ledger half, D8, D9). The pattern is consistent: claims about what a call site does
survive; claims about end-to-end guarantees do not, because the guarantee is assembled from
planes that each swallow their own errors.


---

## f. Papered-over architecture

Seven defects that survive because another plane hides them, ranked by blast radius: O1 corrupts
operator decisions, O2 and O3 lose work, O4–O7 degrade quietly.

**O1 — One status field, three spellings, four readers.** The same worker is `paused`, `detached`
and `busy` on different surfaces at once, so resume is issued against whichever surface the
operator sees. Mechanism: the setter publishes `EventType.WORKER_STATUS`
(`tools/workspace/worker_thread.py:589-606`) while pause paths assign `self.status = "detached"` (`:5807`,
`:6439`, `:6756`) and publish `'status': 'paused'` (`:6442`, `:6759`; ranges `:5809-5816`,
`:6441-6448`, `:6758-6765`); `tools/workspace/worker_runtime.py:1730-1739` coerces, `:623` defines
`UNKNOWN_WORKER_STATUS`. Readers: `web_ui/frontend/src/components/SessionTab.jsx:1215-1258`; `web_ui/backend/workspace_routes.py:779-801`
(entry emits only `"status"`), `:648`, `:888`; `web_ui/backend/health_routes.py:81`, `:100`; disk
`tools/workspace/worker_thread.py:7619-7650`. *Breaks first:* a pause during a worker turn — panel says `paused`,
registry says `detached`. *Fix:* delete the three `self.status = "detached"` writes and route
through the setter at `:589-606`; blast radius three call sites, one vocabulary for every reader.

**O2 — Replay-buffer loss no surface can report.** A reload or second window mid-turn yields a
truncated turn, no error, no counter, no log. Mechanism: `pop(0)` past 100
(`web_ui/backend/bridge.py:2001-2002`); the flush (`:2004-2020`) hands the batch to the first registrant; the
dead-callback swallow sits at `web_ui/backend/event_forwarder.py:96-101`. *Breaks first:* F5 or a second tab
mid-turn — frames consumed by the first registrant, second buffer empty. *Fix:* delete the
`pop(0)` for a counted, logged refusal and flip `:2004-2020` from clear-on-first-read to a
per-consumer cursor; blast radius one method pair.

**O3 — Reconnect replay with no server-side dedup.** A command executes twice after a network
blip. Mechanism: `web_ui/frontend/src/components/SessionTab.jsx:378-401` queues (`:387`), `:417-436` flushes and keeps the queue,
`:404-409` replays after `session_loaded` with `PENDING_REPLAY_SAFETY_MS = 3000` (`:69`), envelope
`{command, ...payload}` (`:390`) with no request id; `web_ui/frontend/src/App.jsx:283` stops at five (`:333-345`)
while `web_ui/frontend/src/components/SessionTab.jsx:497-501` never does. *Breaks first:* the socket dies between `ws.send` and
its ack. *Fix:* add a client-generated `request_id` at `web_ui/frontend/src/components/SessionTab.jsx:390` with a seen-id set on
the handler, and delete the unconditional resend at `:417-436`; blast radius one field and one
set — the best correctness return per line in this document.

**O4 — Every publish inside `except Exception`.** A notification nobody received is
indistinguishable from one received: enforcement stays right while the UI lies. Mechanism:
`web_ui/backend/event_forwarder.py:99-101`, `:114-115`, `:123-124` (bare `pass`), `web_ui/backend/bridge.py:1912-1916`,
`web_ui/backend/server.py:2043-2046`, `agent/events.py:603-609`. *Breaks first:* a permission change applied on disk
that no open tab heard about — enforcement right per `security/security_gate.py:1113`, UI stale until a
poll or reload, because `web_ui/backend/session_routes.py:526-527` returns early with no live bridge. *Fix:*
delete the bare `pass` at `web_ui/backend/event_forwarder.py:114-115` and `:123-124` for counted, logged drops
and return the throw-count from `broadcast` (`:89-101`); blast radius one module.

**O5 — Sleep as synchronisation.** Two writers own one client slice; durability is a timer.
Mechanism: `web_ui/frontend/src/components/WorkerManagementPanel.jsx:869` and `web_ui/frontend/src/components/SessionSidebar.jsx:151` poll 3 s into the slice
the push channel writes (`web_ui/frontend/src/components/SessionTab.jsx:1215-1258`) with nothing sequencing them;
`web_ui/backend/server.py:1292` makes the 30 s flush the only bound on losing a turn to SIGKILL
(`web_ui/backend/server.py:1218-1222`). *Breaks first:* SIGKILL 29 s after a completed turn; a worker dying
between polls renders busy for ≤3 s. *Fix:* delete the two 3 s worker polls — one default
removed, staleness becomes push-driven; blast radius two components.

**O6 — Maps sized by history, not live objects.** Memory and per-broadcast cost grow with every
session and tab ever opened, for the life of the process. Mechanism: `web_ui/backend/server.py:1267-1268` prunes
`_session_flush_versions` only for unbridged sessions, with a comment that without the prune the
map grows for the life of the process; `web_ui/backend/server.py:174` holds `_pending_escalation_askers` with no
visible prune; `web_ui/backend/bridge.py:206` is a module-global `_workspace_id_cache` never invalidated;
`web_ui/backend/event_forwarder.py:69-71` removes callbacks only on explicit unregister. *Breaks first:*
broadcast walk cost scales with registrations while every dead entry is swallowed at `:99-101`.
*Fix:* hold a weak reference to the owning bridge at `web_ui/backend/event_forwarder.py:69-71` so entries die
with their owner; blast radius one container type, no call sites.

**O7 — Frame ordering rests on a monkeypatch.** Arrival order is unprovable:
`WebSocketCommonProtocol._drain_helper` is replaced at `web_ui/backend/server.py:536-556` (`:553-554`), no frame
carries a sequence number, and `web_ui/frontend/src/components/SessionTab.jsx:480-487` has no reorder buffer. *Breaks first:* two
concurrent publishers interleave deltas and the client applies arrival order (inferred — no
runtime probe, see h/7). *Fix:* add a monotonic sequence number at `web_ui/backend/server.py:2070` and drop
out-of-order frames at `web_ui/frontend/src/components/SessionTab.jsx:480-487`, demoting the patch to defence in depth; blast
radius one field, two files.

---

## g. The leak rule is unsatisfiable as written

NS:109-111 requires every dropped or lost event to be "reported as one". Normative in tone, the
sentence has no root, no gate and no mechanism, and the code cannot satisfy it for three
independent reasons.

**1. Four of nine planes have no slot for a fate.** Reporting a fate takes a field to write it
into. Plane 1 dispatches by calling a function — the message is an argument, not a record
(`agent/events.py:595-609`). Plane 2 ends at `await ws.send_json(event)` with failure converted to a
boolean on the socket (`web_ui/backend/server.py:2043-2046`). Plane 3 drops with a bare `pop(0)` that returns
nothing (`web_ui/backend/bridge.py:2001-2002`). Plane 7 is one `threading.Event` bit with no payload at all
(`web_ui/backend/bridge.py:698`). On those planes the fate is not merely unrecorded; there is nowhere to put the
record.

**2. The fate vocabulary is already violated in production code.** Four fates are defined at
NS:104-107 and enumerated at `:113-124`; `web_ui/backend/bridge.py:657-658` writes a sixth in neither list:

```python
                _PAUSE_NO_LIVE_INSTANCE: "noop",
```

"Report the fate" is unenforceable when the code reports a fate the rule does not define: an
auditor reconciling the ledger against `:104-107` meets a row they cannot classify, and the
natural conclusion — corrupt ledger — is wrong.

**3. The rule is filed as a contract but is an intent.** NS:9 defines CONTRACT as a claim with an
executing gate. Nothing asserts this sentence, no test covers it, no code path branches on it. By
the document's own taxonomy it is INTENT under a normative heading.

**The first fix, and this document picks it.** Add a `fate` field to the event envelope, set where
each plane gives up. The envelope is built in the bridge before `event_forwarder.broadcast`
(`web_ui/backend/bridge.py:707` and the forwarder wiring around it); the three drop points that write it are
`web_ui/backend/event_forwarder.py:99-101` (`fate="consumer_error"`), `web_ui/backend/server.py:2043-2046`
(`fate="socket_closed"`), `web_ui/backend/bridge.py:2001-2002` (`fate="buffer_overflow"`). **File to change
first: `web_ui/backend/bridge.py` — add `fate` to the envelope and write `buffer_overflow` at `:2001-2002`.** That
is the smallest edit that makes the rule satisfiable on one plane and creates the field the other
two write into.

**Cost.** The field threads through `web_ui/backend/event_forwarder.py:89-101` and `web_ui/backend/server.py:2037-2048`, frames
grow slightly, and a `fate` set but never read is the same lie with better formatting — so the fix
needs one consumer (a counter dumped from `_flush_sessions_once`, `web_ui/backend/server.py:1257-1281`) or it buys
nothing. **The alternative: write the exemption list into NS:109-111,** naming planes 1, 2, 3 and 7
structurally unreportable and striking "must" for them — one edit, zero code, honest, but it
converts a guarantee into an admission and leaves `"noop"` unclassified until `:113-124` gains a
fifth entry.


---

## h. UNRESOLVED register

Eight items open. Items 1–6 are reads that did not execute — the file tools were disabled by the
context gate before the batch ran — and are reported unresolved, not settled by argument. Items 7
and 8 are runtime probes.

**1. IS:63 — route returns `{"status": "accepted"}` unconditionally.** Probe: read
`web_ui/backend/workspace_routes.py:1927-1940`. Decides it: the return present with no branch on an outcome makes
it FACT; inside a conditional that inspects the enqueue result it is FALSE, and the correct verdict
becomes STALE-ANCHOR at `:1935-1939`.

**2. IS:65 — `acked`/`ok` bounded by `ACK_TIMEOUT_SECONDS`.** Probe: read
`tools/workspace/worker_runtime_process.py:1111-1113` plus `grep -rn "ACK_TIMEOUT_SECONDS" --include=*.py .`.
Decides it: the constant passed as the wait's timeout makes it FACT; a wait with no timeout
argument makes it FALSE and the boolean unbounded.

**3. NS:25 second root.** Probe: read `web_ui/backend/bridge.py:2240-2250`. Decides it: on the pause-latch
read/write path the citation is recoverable and D4 is STALE-ANCHOR at `:2194` only; unrelated code
means both roots are stale and the doc needs `web_ui/backend/bridge.py:698`.

**4. NS:21 ledger half.** Probe: read `tools/workspace/notice_delivery.py:75-85`. Decides it: a ledger append there
makes the ledger half FACT; its absence leaves a queue only and makes `:21` partly FALSE. Owned by
`docs/audit-core-injection-2026-12-09.md` — recorded for completeness, not re-derived.

**5. Control-ledger cross-process append safety.** Probe: `grep -n "open(" agent/control_ledger.py`
and read `record`. Decides it: an `O_APPEND` append survives concurrent processes; a
read-modify-write of the whole file guarded only by the in-process `RLock`
(`agent/control_ledger.py:146`) does not, and plane 8's guarantee then holds for one process.

**6. Any gate on a free-text payload.** Probe: `grep -rn "free-text" tests/ docs/CONTRACTS.md`.
Decides it: a hit asserting absence makes NS:206-207 a contradicted CONTRACT (already FALSE per D6
via `web_ui/backend/bridge.py:3588-3625`); zero hits confirm it is asserted nowhere — INTENT.

**7. RUNTIME PROBE — frame ordering under concurrent publishers.** Probe: start the server, connect
one client, publish thread-tagged deltas from two threads, record arrival order for 1,000 frames.
Decides it: monotonic per-thread order with no intra-delta interleaving confirms the FIFO
assumption and O7 drops to "unproven but holds"; any observed interleaving of one logical delta
confirms O7 as live.

**8. RUNTIME PROBE — enforcement-plane completeness.** Probe: enumerate every executor entry point,
`grep -rn "security_gate\|check_.*permission"` over the executor modules, then one live call each.
Decides it: any executor with a side effect that never reaches `security/security_gate.py:1101-1114` makes
the "only path" half of IS:192-200 FALSE.

---

## i. Ranked recommendations

Ordered by danger averted per line changed.

1. **Add `request_id` at `web_ui/frontend/src/components/SessionTab.jsx:390`, a seen-id set on the command handler, and delete the
   unconditional resend at `:417-436`.** Averts duplicate execution (O3). ~5 lines.
2. **Delete the three `self.status = "detached"` writes** (`tools/workspace/worker_thread.py:5807`, `:6439`,
   `:6756`), route through the setter at `:589-606`. Averts action taken against a status that
   contradicts the panel (O1). ~6 lines deleted, none added.
3. **Delete the bare `pop(0)` at `web_ui/backend/bridge.py:2001-2002`** for a counted, logged refusal exposed
   where the flush runs (`:2004-2020`). Averts silent truncation of a turn (O2); precondition for
   every other loss fix. ~6 lines.
4. **Add `fate` and write it at `web_ui/backend/event_forwarder.py:99-101`, `web_ui/backend/server.py:2043-2046`,
   `web_ui/backend/bridge.py:2001-2002`, plus one consumer.** Makes NS:109-111 satisfiable (section g). ~15
   lines, three files; without the consumer it is cosmetic and ranks last.
5. **Register `"noop"` at NS:113-124 or map it to an existing fate at `web_ui/backend/bridge.py:657-658`.**
   Averts an unclassifiable audit row (D7). One line.
6. **Weak-reference the forwarder's callbacks** (`web_ui/backend/event_forwarder.py:69-71`) so dead entries die
   with their owner. Averts unbounded growth and broadcast cost (O6). ~4 lines.
7. **Delete or raise the 3 s worker polls** (`web_ui/frontend/src/components/WorkerManagementPanel.jsx:869`,
   `web_ui/frontend/src/components/SessionSidebar.jsx:151`). Averts a stale poll overwriting a fresh push (O5). Two defaults
   flipped, no logic added.
8. **Correct four anchors** — NS:25 → `web_ui/backend/bridge.py:698`; NS:109-111 → gate or exemption list;
   NS:166-173 → delete the expired HYPOTHESIS rows; NS:206-207 → free text exists. Zero code.
9. **Gate the free-text contract or drop it:** `web_ui/backend/bridge.py:3588-3625` accepts free text,
   `:3612-3614` returns `False` unrecorded; assert absence in a test or delete NS:206-207. Averts
   a false assurance reaching a security review (D6).
10. **Add a frame sequence number** at `web_ui/backend/server.py:2070`, drop out-of-order frames at
    `web_ui/frontend/src/components/SessionTab.jsx:480-487`, demote the `_drain_helper` patch (`web_ui/backend/server.py:553-554`). ~10 lines,
    and only after probe h/7 justifies it (O7).

**What not to do.** Do not add a retry to plane 2: the close-mark at `web_ui/backend/server.py:2043-2046` exists to
stop exactly that, and a retry over an unreferenced frame turns one silent loss into an unbounded
duplicate stream. Do not raise `_worker_event_buffer_max` (`web_ui/backend/bridge.py:713`) before item 3 —
a larger buffer moves the threshold and keeps the loss unobservable.

---

## j. Evidence appendix

Every citation above, grouped by file. `†` marks the six unexecuted reads (h/1–h/6): unresolved
targets, not evidence.

**agent/events.py** — 571-577, 595-609, 603-604, 608-609.
**web_ui/backend/event_forwarder.py** — 69-71, 89-101, 96-101, 99-101, 114-115, 123-124.
**web_ui/backend/bridge.py** — 206, 647-660, 655-656, 657-658, 659-660, 698, 707, 712-714, 713, 943, 1488,
1627, 1905, 1912-1916, 1986, 1992-2002, 2001-2002, 2004-2020, 2014, 2151-2156, 2194, 2245†,
2271-2275, 2370-2376, 3116-3124, 3588-3625, 3612-3614.
**agent/control_ledger.py** — 145-156, 146, 150, 156, `record` open mode†.
**tools/workspace/worker_runtime.py** — 110, 623, 1730-1739, 1834, 1865-1877†.
**tools/workspace/worker_thread.py** — 589-606, 5807, 5809-5816, 6410, 6439, 6441-6448, 6442, 6756,
6758-6765, 6759, 7619-7650, 11605.
**security/security_gate.py** — 1101-1114, 1111, 1113, 1114.
**tools/workspace/notice_delivery.py** — 75-85†, 155, 174, 291, 412.
**agent/core/message.py** — 4-6.
**session/store.py** — 82-101, 92, 96, 97, 98-101, 343-344, 538-545, 1373-1388.
**web_ui/backend/server.py** — 174, 536-556, 553-554, 1205, 1218-1222, 1223, 1257-1281, 1259-1264, 1267-1268,
1276-1280, 1284-1299, 1292, 1292-1299, 1675-1680, 2037-2048, 2042, 2043-2046, 2054-2080,
2062-2069, 2070.
**web_ui/backend/workspace_routes.py** — 648, 779-801, 888, 1927-1940†, 1935-1939†.
**web_ui/backend/health_routes.py** — 81, 100.
**web_ui/backend/session_routes.py** — 509-542, 526-527, 535, 536-541.
**tools/workspace/worker_runtime_process.py** — 103, 973, 1111-1113†, 1196. **tools/workspace/worker_stale_watchdog.py** — 166,
319, 603. **tools/workspace/worker_bodies.py** — 101. **tools/workspace/worker_execution.py** — 838. **tools/workspace/worker_runtime_main.py** —
169, 237.
**web_ui/frontend/src/components/SessionTab.jsx** — 69, 378-401, 380, 387, 390, 404-409, 417-436, 420-425, 480-487, 497-501, 508+,
1215-1258. **web_ui/frontend/src/App.jsx** — 283, 333-345, 1323. **web_ui/frontend/src/components/WorkerManagementPanel.jsx** — 869.
**web_ui/frontend/src/components/SessionSidebar.jsx** — 118, 151. **web_ui/frontend/src/components/VaultHealthBanner.jsx** — 35. **web_ui/frontend/src/components/RecordContainerPanel.jsx** —
454. **web_ui/frontend/src/components/QueryBar.jsx** — 95-100.
**docs/DESIGN_NERVOUS_SYSTEM.md** — 9, 21, 25, 26, 104-107, 109-111, 113-124, 166-173, 206-207.
**docs/DESIGN_INNER_SIGNALLING.md** — 60-65, 62, 63†, 65†, 192, 192-200.

**Baseline.** `docs/audit-core-injection-2026-12-09.md`: 36,677 B, 364 newlines, 106 rows, 0 banned
words, sections a–j complete — owns the notice plane and core injection, not duplicated here.

---

*Note for the next auditor.* Six citations resolve to code never read in this pass because the file
tools were disabled by the context gate before the batch ran; they are marked `†` and carried in
section h. Closing them is the first work of the next pass.

