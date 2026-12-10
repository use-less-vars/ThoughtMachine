# Audit: core injection of system notices and control signals (2026-12-09)

Scope: every path by which the core (agent, controller, presenter, worker runtime, REST layer)
writes a system notice or a control signal into a session, and what happens to that text
between the injection site and the rendered row.

Method: static read of the named files at the revisions in this workspace. No code was
executed and no test was run; every statement below is either a read of the cited line set or
an explicit `UNRESOLVED` entry naming the probe that would settle it.

Confidence markers used in this document:

- `[R]` read directly in this pass, line-accurate.
- `[G]` line set confirmed by pattern grep; the surrounding text of each hit was read.
- `[D]` doc-sourced claim; the code path behind it was not re-read in this pass and is listed
  in the `UNRESOLVED` register (section f.2).

---

## a. Executive summary

1. Two notice families are live and one is undocumented. `agent/core/message.py:17` defines
   `[SYSTEM NOTIFICATION]`; `:22` and `:64-77` define and build `[System Notice: …]`;
   `docs/system_notifications.md:5` documents only the first. `[R]`
2. The flag is decided twice. Writers set `is_system_notification=True` explicitly
   (`agent/core/message.py:4-6`: deliberately no content sniffing), and
   `web_ui/backend/bridge.py:3116-3124` re-derives it from the content prefix on every
   serialization, so a typed `[System Notice:` inherits the system styling. `[R]`
3. Three mechanisms remove persisted notices from what the model reads:
   `session/history_pruner.py:68` (`keep_system_notifications=False`, applied `:169-174`),
   `agent/core/message_utils.py:43-49`/`:118-124` (orphan skipped), `session/size_bounding.py:112`. `[R]`
4. The worker pause path publishes the pause body twice with different durability. The
   `worker_paused` payload carries `notice=PAUSE_NOTICE_TEXT` (`tools/workspace/worker_thread.py:5815`,
   `:6447`, `:6764`) and the frontend copies that body into a `client_only` transcript row
   (`web_ui/frontend/src/components/chat/adaptWorkerEvent.js:442-450`), which is discarded on the
   next server-driven replace (`web_ui/frontend/src/components/chat/MessageBubble.jsx:679-683`).
   `[R]`
5. The status mirror and the event payload disagree on the detach path: `tools/workspace/worker_thread.py:6439`
   and `:6756` set `"detached"`, while `:6442`/`:6759` hardcode `'status': 'paused'`.
   `/workers/active` reports the first (`web_ui/backend/workspace_routes.py:779-801`), the panel dot follows the
   second (`web_ui/frontend/src/components/WorkerOutputPanel.jsx:303`). `[R]`
6. The notice ledger is an in-process dict (`tools/workspace/notice_delivery.py:155`), so
   `QUEUED` notices are lost when the backend process restarts, while
   `docs/DESIGN_NERVOUS_SYSTEM.md:21` places the notice row's provenance column at `DISK`. `[R]`

---

## b. The two families and the flag contract

### b.1 Families

| family | prefix constant | builder | rendered as |
|---|---|---|---|
| notification | `SYSTEM_NOTIFICATION_PREFIX = '[SYSTEM NOTIFICATION]'` (`agent/core/message.py:17`) | hand-built `Message(role='user', content='[SYSTEM NOTIFICATION] ' + text, is_system_notification=True)` at each site | muted system paragraph, tag stripped (`web_ui/frontend/src/components/chat/MessageBubble.jsx:433-436`, `:438-450`) |
| notice | `SYSTEM_NOTICE_PREFIX = '[System Notice:'` (`agent/core/message.py:22`) | `make_system_notice(text, kind=..., **metadata)` (`agent/core/message.py:64-77`), which closes its own bracket at `:74` | same paragraph; the wrapper entry carries `stripsClosingBracket: true` (`web_ui/frontend/src/components/chat/MessageBubble.jsx:434`) |

`make_system_notice` also writes `metadata={'warning_id', 'system_notice': True, 'kind'}` and
`is_system_notification=True` (`agent/core/message.py:74-76`). `web_ui/frontend/src/components/chat/MessageBubble.jsx:675-677` turns
that `metadata.system_notice` marker into the red `message-system-notice` treatment, so the two
families are visually distinct once the metadata survives the serialization boundary.

`PAUSE_NOTICE_TEXT` (`agent/core/message.py:30-38`) is the single source for the pause body, and
both the agent nudge (`agent/core/agent.py:1652-1654`) and the worker event
(`tools/workspace/worker_thread.py:5815`) read it. The comment block at `agent/core/message.py:24-29` states
that contract explicitly.

### b.2 The flag contract, as written and as implemented

- Written contract: "`is_system_notification` is a regular dict key set explicitly at injection
  sites. No content-based derivation — a user typing `[SYSTEM NOTIFICATION]` in their message
  will **not** be treated as a system notification." (`agent/core/message.py:4-6`)
- Implemented at the web boundary: `web_ui/backend/bridge.py:3117-3124` walks the normalized history and sets
  `is_system_notification = True` when `is_system_notice_text(content)` is true, else
  `setdefault(..., False)`. `is_system_notice_text` accepts a start with either prefix
  (`agent/core/message.py:82-84`), so the re-derivation covers both families and overrides the
  explicit writer flag with a prefix test. `[R]`
- Implemented at the agent boundary: `agent/core/agent.py:1421-1436` compares the stored flag
  against `is_system_notice_text(content)` and logs `Flag inconsistency detected` in both
  directions without changing anything. `[R]`
- Consumers that read the flag: `session/context_builder.py:48`, `:262`,
  `agent/core/message_utils.py:43`, `:118`, `session/size_bounding.py:80-81`,
  `session/history_pruner.py:132-139`, `web_ui/backend/bridge.py:3119-3124`, `web_ui/frontend/src/components/chat/MessageBubble.jsx:645`, `:668`,
  `:672`, `web_ui/frontend/src/components/chat/adaptWorkerEvent.js:425`, `:438`, `:448`, `:458`. `[R]`/`[G]`

Consumer count matters for section (h): `docs/system_notifications.md:34-36` states the flag is
read "only in two internal methods".

---

## c. Producer inventory

Column meanings. **persisted?** answers "is this text written into `session.user_history` (or a
file the session owns)"; event kinds are given with their definition line. **rendered in UI?**
names the renderer that displays the text, not the transport that carries it. **loss mode** names
the mechanism that removes the text, with its line.

| # | producer file:line | text shape | trigger | transport | persisted? (event kind + file:line) | rendered in UI? (renderer file:line) | loss mode |
|---|---|---|---|---|---|---|---|
| 1 | `tools/workspace/worker_thread.py:5809-5816` | `notice: PAUSE_NOTICE_TEXT` + `status: 'paused'` | `_holding_park()` branch inside the turn loop, once per park (`:5804-5805`) | `_publish_event('worker_paused', {...})` | no — `worker_paused` is a worker event, not a conversation row | `web_ui/frontend/src/components/chat/adaptWorkerEvent.js:442-450` → `pauseNoticeContent` (`:167-171`) → `web_ui/frontend/src/components/WorkerOutputPanel.jsx:867` bubble | client-only row, dropped on the next `conversation_changed` replace (`web_ui/frontend/src/components/chat/MessageBubble.jsx:679-683`) |
| 2 | `tools/workspace/worker_thread.py:6441-6448` | same body; payload `status: 'paused'` while `self.status` at `:6439` is `"detached"` when `_detach_requested` | park-wait loop | `_publish_event('worker_paused', {...})` | no | as row 1 | panel shows `paused`, status file says `detached` (`:6439` vs `:6442`) |
| 3 | `tools/workspace/worker_thread.py:6758-6765` | same body; same hardcoded `status: 'paused'` against `self.status` at `:6756` | second park-wait site | `_publish_event('worker_paused', {...})` plus `EventType.WORKER_STATUS` on the global bus (`:6767-6775`) | no | `web_ui/frontend/src/components/WorkerOutputPanel.jsx:303` (`e.data.runtime_status \|\| e.data.status`) | same divergence as row 2 |
| 4 | `tools/workspace/worker_thread.py:589-606` | `execution_state`, `old_execution_state`, ids — no prose | `WorkerBusAdapter` state setter | `EventType.WORKER_STATUS` event | no | `web_ui/frontend/src/components/WorkerOutputPanel.jsx:303`, `:339-381` (per-event mapping); `web_ui/frontend/src/components/WorkerManagementPanel.jsx:820-843` for the polled shape | status is a snapshot; a missed event leaves the dot stale until the next poll |
| 5 | `tools/workspace/worker_thread.py:7619-7650` | `runtime_status`, `current_task`, `last_heartbeat`, `error`, tokens, `started_at`, `paused_manually` | every status change and heartbeat | atomic `status.json` write (FileLock + `os.replace`, `_STATUS_PUBLISH_ATTEMPTS` retries) | yes on disk (not in `user_history`) | `web_ui/backend/health_routes.py:81`/`:100`; `web_ui/backend/workspace_routes.py:407-426`, `:779-801`; `web_ui/frontend/src/components/WorkerManagementPanel.jsx:820-843` | write failure logs "Worker status mirror is STALE until the next turn" (`:7619-7650` block) |
| 6 | `agent/core/agent.py:1652-1657` | `[System Notice: <PAUSE_NOTICE_TEXT>]` via `make_system_notice(kind='pause_nudge')` | pause checkpoint after the LLM call | `_pending_warnings.append(...)` (`:1657`), flushed after turn commit | yes, after flush (`user_history`) | `web_ui/frontend/src/components/chat/MessageBubble.jsx:645-650` (user + flag) → `SystemNoticeText` `:453-459` | flush sites sit after commit; a turn that returns before the flush drops the buffered row (`:666`, `:1462-1465` comment) |
| 7 | `agent/core/agent.py:1691-1696` | `[System Notice: You are resumed...]` `kind='resume_notice'` | `_resume_notice_pending` armed by resume | direct `_add_to_conversation` (deliberately not the pending buffer, `:1675-1679`) | yes | as row 6 | pruned from model context by `session/history_pruner.py:68` + `:169-174` |
| 8 | `agent/core/agent.py:2717-2720` | `[System Notice: You were stopped by the user...]` `kind='stop_notice'` | stream halt, after the partial assistant message commits | direct `_add_to_conversation` | yes | as row 6 | pruned as row 7 |
| 9 | `agent/core/agent.py:1025-1027` | `[SYSTEM NOTIFICATION] Configuration updated: <fields>` | successful config hot-swap | `_add_to_conversation(Message(...))` | yes | `web_ui/frontend/src/components/chat/MessageBubble.jsx:645-650` | client throws the refresh away (`web_ui/frontend/src/components/SessionTab.jsx:815-825`) while the row is persisted |
| 10 | `agent/core/agent.py:1786-1792` | `[SYSTEM NOTIFICATION] Configuration change failed: <detail>. The previous configuration remains active. Please fix the settings and retry.` | failed config apply | `_add_to_conversation` | yes | as row 9 | none observed beyond row 7 pruning |
| 11 | `agent/core/agent.py:1464-1465` | `[SYSTEM NOTIFICATION] <token warning>` + `metadata.warning_id` | `token_warning` inside `_update_tokens_after_tool` | `_pending_warnings` then flush after `turn_transaction.commit()` (`:1462-1465`) | yes | as row 9 | buffered row dropped if the turn returns before the flush |
| 12 | `agent/core/agent.py:1929-1932` | `[SYSTEM NOTIFICATION] <time warning>` | `time_warning` at turn start | `_add_to_conversation` | yes | as row 9 | pruned as row 7 |
| 13 | `agent/core/agent.py:1947-1948` | `[SYSTEM NOTIFICATION] <turn warning>` | `turn_warning` | `_add_to_conversation` | yes | as row 9 | pruned as row 7 |
| 14 | `agent/core/agent.py:1961-1962` | `[SYSTEM NOTIFICATION] <token warning>` + `warning_id` | `token_warning` in the turn loop | `_add_to_conversation` | yes | as row 9 | pruned as row 7 |
| 15 | `agent/core/agent.py:2149-2150` | `[SYSTEM NOTIFICATION] <token warning>` + `warning_id` | `token_warning` raised from a `UsageUpdate` | `_add_to_conversation` | yes | as row 9 | pruned as row 7 |
| 16 | `agent/core/agent.py:2296`, `:2317`, `:2332`, `:2345` | `[SYSTEM NOTIFICATION] Error: <TYPE>: <detail>`; `:2317` is `Error: RATE_LIMIT_EXCEEDED: rate limit exceeded after N attempts` | provider error, rate limit, unexpected exception | `_add_to_conversation` guarded by `if self.session is not None` | yes, when a session is attached | as row 9 | dropped entirely when `self.session is None` (the guard on each line) |
| 17 | `agent/core/agent.py:2885-2887` | `[SYSTEM NOTIFICATION] Context has been summarized. You now have a fresh context window and full access to tools.` | summary pruning path | `user_history.append` after the summary insert | yes | as row 9 | pruned as row 7 — the row that announces a prune is itself prunable |
| 18 | `agent/core/agent.py:2928-2932` | identical text, fallback insertion path (`:2930` inserts the summary, then appends the notice) | summary fallback | `user_history` | yes | as row 9 | as row 17 |
| 19 | `agent/core/agent.py:1887-1890` | `[System Notice: <report detail>]` `kind='report_required'` | `_report_required_detail` armed, consumed at turn start | `_add_to_conversation` | yes | as row 6 | pruned as row 7 |
| 20 | `agent/presenter/agent_presenter.py:104`, `:122`, `:141`, `:178`, `:197`, `:227` | `[SYSTEM NOTIFICATION] <error_msg>` with `is_system_notification=True` | presenter error handlers, each followed by `gui_integration.emit_conversation_changed()` (`:109`, `:127`, `:146`, `:183`, `:202`, `:232`) | `state_bridge._pending_user_history.append(...)` | yes | `web_ui/frontend/src/components/SessionTab.jsx:795-829` → `web_ui/frontend/src/components/chat/MessageBubble.jsx:645` | none beyond row 7 pruning |
| 21 | `agent/controller/__init__.py:778-780` | `[SYSTEM NOTIFICATION] Agent failed to start: <exception>` | agent construction raised (`:770-773`) | `session_obj.user_history.append(...)`; the only event emitted is `{'type': 'error', 'error_type': 'AGENT_CREATION_ERROR'}` (`:781`) | yes | needs a refetch: no `conversation_changed` is emitted | invisible until something else triggers a conversation reload |
| 22 | `web_ui/backend/session_routes.py:580-582`, `:603-610` | free-text permission notice, `kind=_PERMISSIONS_CHANGED_KIND` | a permission change for a live session | `target.inject_system_notice(...)` (`web_ui/backend/bridge.py:3801`), else `deliver_system_notice(..., deliver=None)` (`tools/workspace/notice_delivery.py:291`) | yes when delivered (`web_ui/backend/bridge.py:3753-3762` sink); queued otherwise | `web_ui/frontend/src/components/SessionTab.jsx:892-905` (`permissions_changed`) and `:795-829` | queued notices die with the process (`tools/workspace/notice_delivery.py:155`) |
| 23 | `tools/workspace/notice_delivery.py:174`, `:291`, `:412` | the `text` argument, unvalidated for length or markup beyond `_real_str` (`:159`) | any caller of the ledger | `_pending` dict (`:155`), `drain_notices` (`:412`) | no — in memory only | n/a (it renders wherever the sink puts it) | dropped with an ERROR after `MAX_DRAIN_ATTEMPTS = 3` (`:92`); refusals carry `REFUSAL_MARKER` (`:87`) |
| 24 | `web_ui/frontend/src/components/SessionTab.jsx:949-957` | `msg.text` from a `status_message` event, `role: 'system'`, `client_only` | backend status ack | websocket `status_message` | no | `web_ui/frontend/src/components/chat/MessageBubble.jsx:636` → `SystemNoticeText` | client-only, dropped on replace |

Row count: 24.

Worker stop/resume/complete rows are excluded because a shared reducer builds them:
`web_ui/frontend/src/components/chat/adaptWorkerEvent.js:16-20`, `:433-460` uses fixed strings (`⬤ Worker started`, `⏹ Worker stopped`,
`▶ Worker resumed`, `■ Worker completed`, `⏸ Worker paused`), all `client_only`.

---

## d. Transport and persistence

### d.1 The persistence sink

`web_ui/backend/bridge.py:3753-3762` (`append_system_notice`) is the only half of delivery the bridge owns: it
answers "can I append right now" and stores the row via `make_system_notice` (role `user`,
`is_system_notification` set, `metadata['kind'] == kind`). `inject_system_notice`
(`web_ui/backend/bridge.py:3801`) and `drain_pending_notices` (`web_ui/backend/bridge.py:3823`) decide the fate; the ledger
decides it in `deliver_system_notice` (`tools/workspace/notice_delivery.py:291`).

### d.2 The serialization boundary re-derives the flag

`web_ui/backend/bridge.py:3116-3124` is the last writer of `is_system_notification` before the frontend sees a
row. It ignores the flag the writer stored and re-decides from the prefix
(`is_system_notice_text`). Consequence: a persisted user message whose text starts with
`[System Notice:` is shipped to the frontend as a system row, and a writer that sets the flag
without a recognized prefix (`web_ui/backend/bridge.py:3122`, `setdefault(..., False)` on the else branch) is
shipped as a normal user row.

### d.3 Stream-only signals never persist

`agent/events.py:120` declares `STREAM_ONLY_EVENT_TYPES` (text and reasoning deltas); the agent
yields them at `agent/core/agent.py:2122-2127`; the bridge broadcasts `assistant_delta` /
`reasoning_delta` (`web_ui/backend/bridge.py:4063-4072`, `:4122-4127`); the frontend appends them to an in-flight
buffer only (`web_ui/frontend/src/components/SessionTab.jsx:660-689`, `:746-755`, `:757-767`). A delta never becomes a row. The
persisted counterpart of an interruption is the stop notice at `agent/core/agent.py:2717-2720`, written after
the partial assistant message commits (`:2713-2715`), plus the `interrupted` event at `:2724-2725`.

### d.4 The ledger is in-process

`tools/workspace/notice_delivery.py:155` — `_pending: Dict[str, List[QueuedNotice]] = {}` — is a module-level dict
guarded by `_pending_lock` (`:156`); the docstring at `:153-154` relies on a bridge in the same
process picking it up, so a backend restart drops every `QUEUED` notice.
`docs/DESIGN_NERVOUS_SYSTEM.md:21` lists the provenance as
`DISK:tools/workspace/notice_delivery.py:79,174,291,412`: three anchors (`:174` enqueue, `:291`
deliver, `:412` drain) exist, `:79` does not hold the marker (`REFUSAL_MARKER` is `:87`), and none
of them is a disk write.

### d.5 The drain point

`web_ui/backend/bridge.py:2221` calls `self.drain_pending_notices()` at the top of `continue_session`, before the
query is submitted (`:2219-2220`), so a queued notice surfaces on the next user turn.

---

## e. Render path

### e.1 Bubble selection

`web_ui/frontend/src/components/chat/MessageBubble.jsx:633-658` is the body switch: `system` → `SystemNoticeText` (`:636`); the
`default` arm tests `msg.is_system_notification` (`:645`) and returns `SystemNoticeText` in both
branches of `:647-650` (identical elements, so the token test is redundant).

`web_ui/frontend/src/components/chat/MessageBubble.jsx:670-672` — `effectiveRole` maps `is_summary` → `summary`, flag → `system`, else
the stored role. `:675-677` — `metadata.system_notice === true` selects
`{className: 'message-system-notice', label: 'System notice'}`. `:683` — `client_only === true`
marks the row ephemeral, and `:679-682` documents that such rows disappear on the next
server-driven replace.

### e.2 Tag stripping and the tooltip

`SYSTEM_NOTICE_WRAPPERS` (`:433-436`) holds both families with `stripsClosingBracket` differing.
`stripSystemNoticeWrapper` (`:438-450`) slices the tag, then strips leading `]`, whitespace and
`:` (`:444`). `SystemNoticeText` (`:453-459`) prints the stripped text and sets
`title={text === content ? undefined : content}` (`:456`) — the full raw content becomes the native
tooltip with no length bound. `docs/DESIGN_UI_RENDERING.md:145` states this ("The entire raw
notice… becomes the native tooltip… unbounded"); the wrapper line range the doc cites (`378-405`)
is stale (section h).

### e.3 Rebuild semantics on the client

`web_ui/frontend/src/components/SessionTab.jsx:795-829` handles `conversation_changed` with
`receiveConversationChanged(..., {mode: 'replace', preserveClientOnly: true})`, so the server list
wins and ephemeral rows survive only by that flag. `:815-825` suppresses one rebuild: a change
whose newest row is `[SYSTEM NOTIFICATION] Configuration updated` for the matching provider.
`:783-793` receives `runtime_notice` and renders nothing (`:784` guard), the client half of
`docs/DESIGN_UI_RENDERING.md:12`.

### e.4 Worker surfaces

`web_ui/frontend/src/components/WorkerOutputPanel.jsx:231` (`workerInfo?.runtime_status || 'ready'`), `:237` (dot lookup), `:303`
(event field preference `runtime_status` then `status`), `:339-381` (per-event mapping:
`worker_paused` → `paused` at `:370`, `worker_resumed` → `ready` at `:377`, `worker_completed` →
`ready`, `worker_error` → `error`), `:624-671` (stop/pause/resume handlers).
`web_ui/frontend/src/components/WorkerManagementPanel.jsx:820-843` polls `/workers/active` with `runtime_status: e.status ??
e.runtime_status`; `:143-146` is the label lookup.

`web_ui/backend/workspace_routes.py:648` is `GET /{ws_id}/workers` (templates only); `/workers/active` is `:888`
and `:779-801` emits `{"status": getattr(thread, "status", "unknown")}` with no `runtime_status`
key, so the two readers consume different field names for one concept.

---

## f. Loss inventory and unresolved items

### f.1 Ranked loss modes

| rank | loss | mechanism | consequence |
|---|---|---|---|
| L1 | model never sees its own notices | `session/history_pruner.py:68` default `keep_system_notifications=False`, applied at `:169-174` | the pause nudge, stop notice, resume notice and token warnings are dropped from the pruned region; the docstring at `:60-61` states "If False, drop them entirely" |
| L2 | orphan notice dropped during grouping | `agent/core/message_utils.py:43-49` and `:118-124` ("Else: orphan notification, skip it"), plus the inline copy at `session/context_builder.py:48-49` | a notice that arrives before any turn has started is not in any turn and is not in the context |
| L3 | notice dropped by size bounding | `session/size_bounding.py:107-117` keeps only `role == "user" and not _is_system_notification(msg)` (`:112`) | the older region of a large session loses every notice |
| L4 | notice dropped by the store's hard cap | `session/store.py:438-439` pops `user_history[0]` until the payload fits `SESSION_SIZE_CAP_BYTES` (`session/size_bounding.py:40`, 2,000,000 bytes) | oldest rows go first with no type filter, so the audit trail erodes silently |
| L5 | client discards a refresh for a persisted row | `web_ui/frontend/src/components/SessionTab.jsx:815-825` suppresses `conversation_changed` for `[SYSTEM NOTIFICATION] Configuration updated` | `agent/core/agent.py:1027` persisted the row, the client keeps the pre-change transcript until something else refreshes |
| L6 | controller failure row never broadcast | `agent/controller/__init__.py:778-781` appends and emits only an `error` event | the sentence "Agent failed to start: …" exists in the session file and is invisible in a live UI |
| L7 | worker status divergence | `tools/workspace/worker_thread.py:6439`/`:6756` set `"detached"`; `:6442`/`:6759` send `'status': 'paused'` | `/workers/active` says `detached` (`web_ui/backend/workspace_routes.py:779-801`), the panel dot says `paused` (`web_ui/frontend/src/components/WorkerOutputPanel.jsx:303`) |
| L8 | queued notice lost on restart | `tools/workspace/notice_delivery.py:155` in-process dict | `QUEUED` is not a durability promise; only the refusal marker (`:87`) survives in logs |
| L9 | buffered warning lost when the turn ends early | `agent/core/agent.py:666` buffer, flush sites after commit (`:1462-1465`) | a turn that returns at `:2296`/`:2332`/`:2345` leaves the buffered warning unflushed; the resume path avoids the buffer for exactly this reason (`:1675-1679`) |
| L10 | unbounded tooltip | `web_ui/frontend/src/components/chat/MessageBubble.jsx:456` | the whole raw notice is stored in a DOM `title`, so one long notice inflates every rendered row |
| L11 | emergency mode drops notices with ordinary rows | `session/context_builder.py:373-376` skips the oldest 20% of `non_system` | notices are `role='user'` and therefore inside `non_system` (`:369-370`), so they are skippable |

### f.2 UNRESOLVED register

| id | question | why static reading does not settle it | named probe |
|---|---|---|---|
| U1 | Does the Qt GUI render notices, and with what tag handling? | `docs/system_notifications.md:54` states the Qt GUI reads `user_history` directly through `MessageRenderer`; no Qt source was read in this pass | `grep -rn "MessageRenderer\|is_system_notification" qt_gui/` and read the renderer branch for `role == 'user'` |
| U2 | Who can emit `status: null` to a status reader? | `tools/workspace/worker_thread.py:3003` types `self.status: str`; `web_ui/backend/workspace_routes.py:779-801` uses `getattr(thread, "status", "unknown")`; `web_ui/backend/health_routes.py:81`/`:100` read `runtime_status` from the JSON with a `"unknown"` default; `tools/workspace/worker_runtime.py:1730-1739` coerces non-`str`/empty to `UNKNOWN_WORKER_STATUS` (`:623`). No producer of a null was located | run one session with `/workers/active` polled at 1 Hz across stop/pause/resume and dump the raw JSON; `grep -n '\"status\": null' web_ui/backend/logs/*` |
| U3 | Is `runtimeNotices` written anywhere, and by whom? | `docs/DESIGN_UI_RENDERING.md:12` states it is written and never read; the writer was not located | `grep -rn "runtimeNotices" web_ui/ tools/ agent/` |
| U4 | Does the worker bus drop user-role forwarded events? | `docs/gen80-engineer-report.md:46` cites `tools/workspace/worker_thread.py:780-783`; that range was not read in this pass | read `tools/workspace/worker_thread.py:770-800` and the forwarding predicate |
| U5 | Which flush sites exist for `_pending_warnings`, and can they be skipped? | the sites after commit were read in comment form (`agent/core/agent.py:1462-1465`); an exhaustive call graph was not built | `grep -n "_pending_warnings" agent/core/agent.py` and read each flush site's guard |

---

## g. Hypothesis verdicts

| id | hypothesis (source) | verdict | evidence |
|---|---|---|---|
| G1 | `config_changed` is routed to `notify` and applied on drain (`docs/DESIGN_NERVOUS_SYSTEM.md:166-170`) | CONFIRMED, with a bypass | the producer exists (`agent/core/agent.py:1025-1027`) and lands as a conversation row, not through the ledger (`tools/workspace/notice_delivery.py:174`); the drain (`web_ui/backend/bridge.py:2221`) only serves the ledger path |
| G2 | `permission_changed` is routed to `notify` (`docs/DESIGN_NERVOUS_SYSTEM.md:166-170`) | CONFIRMED | `web_ui/backend/session_routes.py:580-582` (inject) and `:603-610` (queue) with `kind=_PERMISSIONS_CHANGED_KIND`; client arm `web_ui/frontend/src/components/SessionTab.jsx:892-905` |
| G3 | A notice carries its origin through to the rendered marker (`docs/DESIGN_NERVOUS_SYSTEM.md:196-207`) | REFUTED | no origin field exists: `grep 'origin' agent/core/message.py` returns 0 matches, and `make_system_notice` (`:64-77`) writes only `warning_id`, `system_notice`, `kind`; the rendered marker is the content prefix, not an origin label |
| G4 | A signal payload carries no free-text field (`docs/DESIGN_NERVOUS_SYSTEM.md:196-207`, CONTRACT clause) | REFUTED | `worker_paused` carries `notice: PAUSE_NOTICE_TEXT` (`tools/workspace/worker_thread.py:5815`); the ledger takes arbitrary `text` (`tools/workspace/notice_delivery.py:291`) |
| G5 | `is_system_notification` is set only at injection sites, with no content sniffing (`agent/core/message.py:4-6`) | REFUTED at the web boundary | `web_ui/backend/bridge.py:3116-3124` re-derives the flag from the prefix; the agent logs the inconsistency instead of preventing it (`agent/core/agent.py:1421-1436`) |
| G6 | The flag is read only in two internal methods (`docs/system_notifications.md:34-36`) | REFUTED | 11 consumer sites enumerated in b.2 |
| G7 | The flag does not cause notifications to be filtered out of the context (`docs/system_notifications.md:40`) | CONFIRMED for `SummaryBuilder.build` (`session/context_builder.py:364-370` passes non-`system` rows through), REFUTED for turn grouping and bounding (`agent/core/message_utils.py:43-49`, `session/size_bounding.py:112`) |
| G8 | `SummaryBuilder` copies all messages including notifications (`docs/system_notifications.md:52`) | CONFIRMED with one exception | `session/context_builder.py:364-370`; exception: emergency mode drops the oldest 20% of `non_system` (`:373-376`) |
| G9 | The pause notice reaches the operator through a file-IPC channel (`nervous_msg`, `ctrl_channel_msg`, `pause_gaps_msg`) | REFUTED | `grep` for all three names across the tree returns 0 hits; the transport is `_publish_event` (`tools/workspace/worker_thread.py:5809`, `:6441`, `:6758`) |
| G10 | The worker payload and the worker status file agree on the pause state | REFUTED on the detach path | `:6439` vs `:6442`, `:6756` vs `:6759`; the readers disagree at `web_ui/backend/workspace_routes.py:779-801` vs `web_ui/frontend/src/components/WorkerOutputPanel.jsx:303` |
| G11 | `runtime_notice` events reach a renderer | DEFERRED to U3 | `web_ui/frontend/src/components/SessionTab.jsx:783-793` receives with no render; `docs/DESIGN_UI_RENDERING.md:12` states the channel is write-only |

---

## h. Stale documentation and exact corrections

| doc | claim as written | measured | correction to apply |
|---|---|---|---|
| `docs/system_notifications.md:5` | one family: `role='user'` with `[SYSTEM NOTIFICATION]` prefix and `metadata` flag | two families; the second is `[System Notice: …]` built by `make_system_notice` (`agent/core/message.py:22`, `:64-77`) and carries `metadata.system_notice` (`:76`) | add the notice family, its closing bracket (`:74`) and its red treatment (`web_ui/frontend/src/components/chat/MessageBubble.jsx:675-677`) |
| `docs/system_notifications.md:34-36` | the flag is read "only in two internal methods" (`_find_summary_insertion_index`, `_group_messages_into_turns`) | 11 consumer sites (b.2) | replace the "only" with the enumerated list or drop the sentence |
| `docs/system_notifications.md:40` | the flag "does not cause notifications to be filtered out" | true for `SummaryBuilder.build`; false for `agent/core/message_utils.py:43-49` (orphan skip) and `session/size_bounding.py:112` | split the sentence: context assembly keeps them, turn grouping and bounding drop them |
| `docs/system_notifications.md:48` | "appended to `user_history` immediately… No deletion or reordering" | `session/store.py:438-439` pops the oldest rows under the cap; `history_pruner` rewrites the old region | add the two deletion paths |
| `docs/system_notifications.md:52` | `SummaryBuilder` copies all messages including notifications | true except emergency mode (`session/context_builder.py:373-376`) | add the emergency-mode exception |
| `docs/DESIGN_UI_RENDERING.md:115` | wrappers and `SystemNoticeText` at `MessageBubble 378-405` | `SYSTEM_NOTICE_WRAPPERS` at `:433-436`, strip at `:438-450`, `SystemNoticeText` at `:453-459`, `title` at `:456` | re-anchor to `:433-459` |
| `docs/DESIGN_NERVOUS_SYSTEM.md:21` | notice provenance `DISK:…:79,174,291,412` | `:174`/`:291`/`:412` correct; the marker is `:87`; the queue is in memory (`:155`) | change the column to `MEMORY` and re-anchor `:79` → `:87`, `:155` |
| `docs/DESIGN_NERVOUS_SYSTEM.md:13-26` | seven-path table of signal producers | missing the worker lifecycle path (`tools/workspace/worker_thread.py:5809`, `:6441`, `:6758`) and the client-only transcript family (`web_ui/frontend/src/components/chat/adaptWorkerEvent.js:428-460`) | add two rows; both carry prose (`PAUSE_NOTICE_TEXT`) and neither persists |
| `docs/DESIGN_NERVOUS_SYSTEM.md:172-173` | `config_changed` and `permission_changed` rows are HYPOTHESIS until 2026-12-18 | both producers were located (G1, G2) | promote both rows to measured and delete the expiry note |
| `docs/GUARANTEES.md` | no notice or notification guarantee | `grep -n "notice\|notification" docs/GUARANTEES.md` returns 0 matches | add one guarantee: every notice reaches a terminal fate (`delivered`/`queued`/`refused`/`dropped`) or is reported as a leak, per `docs/DESIGN_NERVOUS_SYSTEM.md:104-111` |

---

## i. Ranked recommendations

R1. Delete the content re-derivation at `web_ui/backend/bridge.py:3116-3124` and ship the stored flag. The
normalizer sets the flag from `is_system_notice_text(content)` and defaults it to `False` on
every other row; that makes the persisted flag advisory and lets a typed prefix pass as a system
row. Replace the block with `m.setdefault("is_system_notification", False)` after a one-shot
migration that stamps the flag on legacy rows at load time.

R2. Flip `PruningPolicy.keep_system_notifications` to `True` (`session/history_pruner.py:68`), or
delete the notification branch at `:169-174` so notifications fall into the turn path. L1 is the
largest loss: the model stops seeing the pause and stop instructions that were written for it.

R3. Send `self.status` instead of the literal at `tools/workspace/worker_thread.py:6442` and `:6759`. Two bytes of
change remove L7 and make the event payload and `status.json` (`:7619-7650`) agree on `detached`.

R4. Delete the suppress filter at `web_ui/frontend/src/components/SessionTab.jsx:815-825`. The row it suppresses is persisted
(`agent/core/agent.py:1027`), so suppressing the refresh leaves the transcript behind the store; the
duplicate-row problem the filter solved is better handled by `preserveClientOnly` (`:795-829`).

R5. Delete the `while payload_size_bytes(data) > SESSION_SIZE_CAP_BYTES:
data['user_history'].pop(0)` loop at `session/store.py:438-439`, or pre-pend a filter that prefers
to drop the oldest non-notification, non-final row. As written, the cap erodes exactly the rows the
audit trail depends on.

R6. Add `emit_conversation_changed()` after `agent/controller/__init__.py:780`. The failure row is
persisted and never broadcast (L6).

R7. Bound the tooltip at `web_ui/frontend/src/components/chat/MessageBubble.jsx:456`: `title={text === content ? undefined :
content.slice(0, 200)}`. L10 is a per-row cost with no reader benefit past one line.

R8. Delete the redundant branch at `web_ui/frontend/src/components/chat/MessageBubble.jsx:647-650`. Both arms return
`<SystemNoticeText content={msg.content} />`; the token test has no effect.

R9. Add the `docs/DESIGN_NERVOUS_SYSTEM.md:196-207` CONTRACT test, in the form the doc names: assert
that a signal payload has no free-text field and that a notice carries its origin to the rendered
marker. G3 and G4 record both halves as refuted today; the test is the only thing that keeps them
refuted.

---

## j. Evidence appendix

| file | lines cited | what the line set establishes |
|---|---|---|
| `agent/core/message.py` | `4-6`, `17`, `22`, `30-38`, `64-77`, `82-84` | the two prefixes, the pause body, the no-sniffing contract, `make_system_notice` output shape |
| `agent/core/message_utils.py` | `11`, `43-49`, `94`, `118-124` | turn grouping appends a notification to the current turn, skips an orphan |
| `agent/core/agent.py` | `38-40`, `666`, `980`, `1025-1027`, `1421-1436`, `1450`, `1462-1469`, `1652-1657`, `1675-1679`, `1691-1696`, `1786-1792`, `1887-1890`, `1929-1932`, `1947-1948`, `1961-1962`, `2122-2127`, `2149-2150`, `2296`, `2317`, `2332`, `2345`, `2713-2720`, `2724-2725`, `2885-2887`, `2928-2932` | every agent-side producer, the two notice families in use, the flag guard, the stream-only yields |
| `agent/events.py` | `108-109`, `120`, `551-552`, `651` | `TEXT_DELTA`/`REASONING_DELTA` are declared stream-only |
| `agent/presenter/agent_presenter.py` | `104`, `109`, `122`, `127`, `141`, `146`, `178`, `183`, `197`, `202`, `227`, `232` | six presenter producers, each paired with `emit_conversation_changed()` |
| `agent/presenter/event_processor.py` | `56-57`, `229`, `243` | the presenter's own emit sites |
| `agent/presenter/gui_integration.py` | `93` | `emit_conversation_changed` definition |
| `agent/controller/__init__.py` | `770-781` | the failure row is appended and not broadcast |
| `session/context_builder.py` | `38-49`, `262`, `295`, `315`, `359-370`, `373-376`, `383`, `398-400` | the inline fallback skip, `SummaryBuilder` classification, emergency-mode skip |
| `session/history_pruner.py` | `60-61`, `68`, `132-139`, `142`, `150`, `155-174`, `188` | the pruning default and the branch that drops notifications |
| `session/size_bounding.py` | `9-19`, `40`, `80-81`, `107-117` | cap constant, notification predicate, older-region filter |
| `session/store.py` | `425-440` | the hard-cap `pop(0)` loop |
| `tools/workspace/notice_delivery.py` | `42-44`, `50-54`, `87`, `92`, `153-159`, `168-174`, `291-300`, `412` | the ledger: fate vocabulary, in-process queue, refusal marker, drain |
| `tools/workspace/worker_thread.py` | `589-606`, `3003`, `5804-5816`, `6436-6448`, `6750-6775`, `7619-7650` | the pause publish sites, the status setter, the status mirror |
| `tools/workspace/worker_runtime.py` | `623`, `1730-1739` | `unknown` coercion on status read |
| `web_ui/backend/bridge.py` | `2219-2221`, `3036`, `3062`, `3114-3126`, `3748-3753`, `3801`, `3823`, `4063-4072`, `4122-4127`, `1493-1507` | drain point, serialization re-derivation, sink, delta broadcasts |
| `web_ui/backend/session_routes.py` | `570-610` | permission notice inject/queue with the refusal marker |
| `web_ui/backend/workspace_routes.py` | `407-426`, `648`, `779-801`, `804-885`, `888` | `/workers` vs `/workers/active` shapes |
| `web_ui/backend/health_routes.py` | `81-87`, `100` | status read with the `runtime_status` default |
| `web_ui/frontend/src/components/chat/MessageBubble.jsx` | `414-421`, `428-450`, `453-459`, `633-658`, `664-683`, `690-700` | wrapper table, strip, tooltip, role selection, `client_only` |
| `web_ui/frontend/src/components/chat/adaptWorkerEvent.js` | `16-20`, `158-171`, `425-460` | fixed lifecycle strings, pause body from `response.notice`, `client_only` rows |
| `web_ui/frontend/src/components/SessionTab.jsx` | `182-190`, `660-689`, `746-755`, `757-767`, `783-793`, `795-829`, `892-905`, `949-957`, `1215-1258` | every client arm that receives a notice, delta or signal |
| `web_ui/frontend/src/components/WorkerOutputPanel.jsx` | `231`, `237`, `303`, `339-381`, `624-671` | status derivation, per-event mapping, control handlers |
| `web_ui/frontend/src/components/WorkerManagementPanel.jsx` | `143-146`, `820-843` | polled status mapping |
| `docs/system_notifications.md` | `5`, `13`, `34-36`, `40`, `48`, `52`, `54`, `58`, `66-70`, `78` | the documented contract this audit measures against |
| `docs/DESIGN_NERVOUS_SYSTEM.md` | `13-26`, `21`, `104-111`, `117-124`, `145-148`, `166-170`, `172-173`, `196-207` | the seven-path table, the fate vocabulary, the hypothesis rows, the intent-only contract |
| `docs/DESIGN_UI_RENDERING.md` | `12`, `24`, `32`, `54`, `56`, `64`, `114-115`, `145` | the rendering contract and the doc's line anchors |
| `docs/gen80-engineer-report.md` | `36`, `46`, `63-65`, `69` | carried-forward claims; D14b and the forwarding drop are in U4 |
| `docs/GUARANTEES.md` | (no matches) | the guarantee gap recorded in section h |

Totals: 24 producer rows, 11 loss modes, 11 verdicts, 5 unresolved, 10 doc corrections, 9 recommendations.
