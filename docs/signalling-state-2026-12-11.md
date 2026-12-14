measured: 2026-12-11
base: dev 84ccf593 (#650 merged); the measurements were taken on the tree at 793ad882 - the only difference is tests/test_host_port.py, +81 lines, which no verdict here depends on
method: static read, no test execution

# Signalling state — worker completion, 2026-12-11

Scope: the path a `worker_completed` signal actually takes, what the agent can
observe of it while a turn is blocked, and the places where an emitter and a
reader disagree. Every line number was read from the tree at `dev 793ad882`.
Nothing here was executed: no test, no build, no runtime probe. Where a claim
is about behaviour rather than text, the cited lines are the whole evidence.

---

## 1. Transport chain: `worker_completed` → browser

One row per hop, in order.

| # | hop | site | line | what it does |
|---|-----|------|------|--------------|
| 1 | emit | `tools/workspace/worker_thread.py` | 7196 | `self._publish_event('worker_completed', {'status': final_status, 'worker_name': ...})` |
| 2 | stamp | same | 7864–7868 | injects `worker_name` if absent, then `_stamp_instance_identity(data, instance_id, instance_label)` |
| 3 | drop gate | same | 7869–7886 | `if self._event_bus is None or create_event is None or EventType is None: ... return` — one WARNING per worker lifetime, then silence forever |
| 4 | publish | same | 7896+ | `create_event(..., source="worker", session_id=self.session_id or self.worker_name)` then `bus.publish` |
| 5 | subscribe | `web_ui/backend/bridge.py` | 911, 1509 | `_subscribe_to_worker_events`, `_subscribe_to_worker_bus` |
| 6 | session filter | same | 1869–1883, 1895 | `_event_belongs_to_this_session` — deny-by-default: a non-empty `session_id` must equal the bridge's session or the event is dropped |
| 7 | normalise | same | 1901–1909 | `event_dict = {'type': f'worker:{event.type.value}', 'worker_name', 'instance_id', 'instance_label', 'session_id', 'timestamp', 'data'}` |
| 8 | buffer | same | 1912, 1999–2021 | `_buffer_worker_event` runs *before* the no-callback gate; ring max 100 (`_worker_event_buffer_max`), oldest popped, `_worker_event_buffer_dropped` bumped under the lock, WARNING logged |
| 9 | fan-out | same | 1913–1923 | no callbacks → buffered and return; else `for cb in list(self._forwarder._callbacks.values()): cb(event_dict)` |
| 10 | wire | `web_ui/backend/server.py` / frontend | 1985; `apiBase.js:18`, `App.jsx:299`, `SessionTab.jsx:472` | `async def websocket_endpoint(ws: WebSocket, ...)`; browser opens `new WebSocket(wsUrl())` |

Wire = **WebSocket**, one per tab. It is not SSE: `grep -rn "EventSource\|text/event-stream"`
over `web_ui/frontend/src` and `web_ui/backend` returns **0** hits.

Replay: `_flush_worker_event_buffer` (2023) drains the ring to the *just
registered* callback only, so an F5 gap is filled but a connected tab never
double-receives. Overflow is counted at 2015 and logged at 2018–2021; the
counter is never exposed to a reader — no route, no event field.

---

## 2. Asynchrony: two completion records, one poll, no wake

### 2a. Where a completion is recorded

| sink | site | line | post-write action |
|---|---|---|---|
| registry mirror | `tools/workspace/job_registry.py` `_on_event` | 90, 118–122 | `self.update(job_id, status="completed", preview=..., completed_at=_now_iso(), ...)` — and nothing else |
| direct store | `job_registry.py` `complete()` | 246, 286–295 | dict writes (`status`, `result`, `preview`, `completed_at`, `updated_at`) then `return copy.deepcopy(job)` |

Both are **pull-only**: no `EventBus.publish`, no `queue.put`, no callback,
no `notify` argument anywhere in `complete()`'s signature (246–247). `_on_event`
is wrapped `try: ... except Exception: pass` (92, 123–124), so a failing mirror
is invisible. A completion therefore reaches two places: the registry, and the
worker's own bus — and the bus path fans out to *browser callbacks*
(`bridge.py:1918`), never to the agent.

### 2b. What the agent can observe of a completion

Only the registry, and only by asking. The one agent-facing reader is
`_action_join` (`worker_thread.py:11513`), a loop that re-reads the registry and
`sleep(0.25)` (11699). Its exits:

| exit condition | line | `status` returned | job afterwards |
|---|---|---|---|
| session main paused | 11622–11637 | `paused` | pending, wait aborted |
| worker paused/detached | 11639–11647 | `paused` | pending |
| worker killed | 11649–11658 | `stopped` | did not reach terminal state |
| thread not alive | 11659–11667 | `stopped` | did not reach terminal state |
| deadline | 11668–11676 | `timeout` | **still running, still in registry** |
| cancel token | 11682–11698 | `interrupted` (`interrupted: True`) | "the job was NOT cancelled and remains in the registry" |

The timeout branch's own words (11675): `"Timed out after {total}s waiting for
job; last known status: {last_status}."` — a budget expiry, not a job outcome.
The `interrupted` branch is the same shape: waiting stopped, work continued.

### 2c. The agent turn loop's blocking wait

`web_ui/backend/bridge.py`:

| element | line |
|---|---|
| `self._query_queue: queue.Queue = queue.Queue()` | 701 |
| producers: `self._query_queue.put(_queue_payload(query, images))` | 2227, 2291 |
| blocking read: `self._query_queue.get(timeout=0.5)` | 4278 |
| `except queue.Empty: continue` | 4279–4280 |
| `[STOP]` / `[RESET]` sentinels | 4283, 4285 |

### 2d. Conclusion

**No wake path exists.** The turn loop blocks only on `_query_queue` (4278), and
the only writers to that queue are the two user-query producers (2227, 2291)
plus the `[STOP]`/`[RESET]` sentinels (4283, 4285). A worker completion writes
to the registry, not to that queue. Consequently a completion produced *after*
the agent stopped waiting is observable only by a later poll — a further `join`,
a `/workers/active` read, or the browser's socket — and nothing in the process
tells the agent to make one. The completion is durable in the registry
(`complete()` 246–295) and simultaneously unreachable from the blocked turn.

---

## 3. Delta: `/workers/active` emits 10 fields, the panel reads 20

Emitter: `_worker_active_entry`, `web_ui/backend/workspace_routes.py:779–801`
(plus `_worker_queued_queries` at 774–776). Reader:
`web_ui/frontend/src/components/WorkerManagementPanel.jsx:830–853`.

| field | emitted | read at | when absent |
|---|---|---|---|
| `worker_name` / `name` | 792, 796 | 831 | — |
| `instance_id` | 793 | 832 | — |
| `status` | 794 | 837–838 | — |
| `elapsed` | 795 | 839 | — |
| `session_id` | 797 | 840 | — |
| `last_heartbeat` | 798 | 841 | — |
| `container_id` | 799 | 842 | — |
| `queued_query_count`, `queued_query_ids` | 776 via 800 | 849–850 | — |
| `instance_label` | **no** | 836 | client-side fallback `name#id` |
| `runtime_status` | **no** | 837 | falls back to `e.status`, still renders |
| `description` | **no** | 843 | `''` → Description column always empty |
| `tools` | **no** | 844 | `[]` → Tools cell always 0 |
| `permission_footprint` | **no** | 845 | `{}` → footprint never shown |
| `current_context_tokens` | **no** | 846 | no context ratio → no context bar |
| `max_context_tokens` | **no** | 847 | same |
| `paused_manually` | **no** | 848 | `undefined` → pause badge never renders |
| `time_since_last_query` | **no** | 851 | never shown |
| `current_task` | **no** | 852 | `undefined` → task strip never renders |

The absence is currently *pinned by test*: `tests/test_active_workers.py:119–120`
loops `("system_prompt", "tool_classes", "tools", "instance_label",
"runtime_status")` and asserts those template-only keys do not appear on a live
entry. Any fix in this area inverts that assertion deliberately.

---

## 4. Five slices

Each slice names its flag, its sites, and the test that would falsify it.
`ADDITIVE` = new key/path, existing behaviour unchanged when unused.
`BEHAVIOUR-CHANGING` = an existing return value, payload or timing changes.

### S1 — completion notice onto the turn queue — ADDITIVE
Subscribe the agent side to the edge that already exists: in
`bridge.py:_on_worker_completed` (1833–1849), after the forward at 1838, put a
`[WORKER_DONE worker=<name> job=<id> status=<status>]` item on `_query_queue`
(701) behind a default-off flag.
*Falsifying test*: publish a session-matching `WorkerCompletedEvent`, then
`bridge._query_queue.get_nowait()` must yield the notice; with the put removed
the queue stays empty.

### S2 — a notify hook on `JobRegistry.complete()` — ADDITIVE
`complete()` (246–295) grows `notify=None`; called once outside the lock after
the record is written, and a `completions_unread` counter is added to the stats
surface. Default `None` reproduces today's behaviour byte-for-byte.
*Falsifying test*: `complete()` with no hook still returns a deepcopy with the
same fields and the counter increments by one; a hook receives the record once.

### S3 — resumable join — BEHAVIOUR-CHANGING
`_action_join` (11513): the `timeout` branch (11668–11676) additionally returns
`"resumable": True`, and a second join on a `job_id` that previously timed out
reads the record instead of spending a fresh budget.
*Falsifying test*: join a slow job with a 0.1 s budget → `timeout`; after the
worker finishes, join the same `job_id` → `completed`. Today the second join
re-waits and can time out again.

### S4 — emit the 10 missing `/workers/active` fields — BEHAVIOUR-CHANGING
`_worker_active_entry` (791–801) adds the ten rows marked **no** in §3. The JSON
payload grows and the exact-set assertion in `tests/test_active_workers.py`
(115–123) inverts.
*Falsifying test*: assert the emitted key set equals the 20-key reader set;
today any of the ten is absent.

### S5 — buffer-drop visibility — ADDITIVE (depends on S1)
`_worker_event_buffer_dropped` (720, 2015) is counted and logged (2018–2021) but
never surfaced. Carry it as a machine-readable field on the S1 notice and on the
overflow WARNING.
*Falsifying test*: push 101 events with no callback registered, assert the next
notice/WARNING reports `dropped >= 1`; today the count exists only inside the log
string.
