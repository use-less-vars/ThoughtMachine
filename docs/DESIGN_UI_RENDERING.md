# DESIGN_UI_RENDERING — the frontend signal renderer

**Status:** audit + design. This document changes no code: it measures what the frontend does today and proposes the shape it should have.
**Base:** `origin/dev` @ `fcf9dae` (2026-12-03). Paths are relative to `web_ui/frontend/src/` unless stated otherwise.
**Author:** Agent 2 (Infra 68, Dispatch 036-A). **Companion:** `docs/DESIGN_INNER_SIGNALLING.md` (backend).
**Line-number caveat:** every anchor below was read from the working tree; a handful of `SessionTab.jsx` worker-event case numbers and `useStore` mode branches are marked `~` because they came from a search hit that was not re-read line-by-line.

---

## 0. Diagnosis in one paragraph

The view layer is **already unified** — `WorkerOutputPanel.jsx:867` renders the same `<MessageBubble>` the chat transcript renders (`ChatPanel.jsx:185`). What is forked is the **model layer** underneath it: three row-builders, three dedupers, two identity schemes, no view-model type, and no preferences layer. So "workers render differently from the main agent" is not a duplicated-component problem that a shared component would fix; it is a row-shape and identity problem. And the four specific annoyances — no copy button on some blocks, hover panels that never go away, thinking blocks open by default, notices that outlive their relevance — each trace to a *missing layer*, not a missing widget: (a) no stable row identity (chat keys are array positions, `ChatPanel.jsx:185`), (b) no block model (copy is defined over `msg.content`, not over what is drawn), (c) no `uiPrefs` store (the only persisted UI values are eight unrelated `localStorage` keys), (d) no channel for control signals (`runtimeNotices` is written and never read).

Design conclusion: **one row shape, one fold, one set of blocks, one action bar, one preference store, one signal classifier.** §4 and §5.

---

## 1. Present state: two pipelines over one leaf renderer

### 1.1 Pipeline A — the chat transcript (server-shaped rows)

```
session JSONL (server truth)
  → bridge.py / session_manager.py `_normalize_for_frontend`   (rows already carry role/tool_call_id/is_final)
  → WS `conversation_changed`  → SessionTab.jsx:795-852
  → useStore.receiveConversationChanged(..., { mode })          useStore.js:472-504
      mode 'replace'  → foldToolRows([], incoming) + preserveClientOnly tail        :484-493
      mode 'append'   → foldToolRows(prev, incoming)                                :478
      mode 'prepend'  → foldToolRows(incoming, prev)                                :482
  → foldToolPair (useStore.js:106-126) collapses a call+result pair into ONE row
  → ChatPanel messages.map((msg, i) => <MessageBubble key={i} .../>)                ChatPanel.jsx:184-186
  → MessageBubble → role switch → {AssistantContent | ToolCallContent | RespondToolCallContent | TruncatableContent | SystemNoticeText}
```

Writers into `sessionMessages` (all five in `SessionTab.jsx`, all through the one action):

| line | event | mode | row it appends |
|---|---|---|---|
| 837-841 | `conversation_changed` | `replace` + `preserveClientOnly` | the server's normalised history |
| 866 | `more_messages` | `prepend` | older history page |
| 951-957 | `status_message` | `append` | `{role:'system', is_system_notification:true, client_only:true}` |
| 1281-1285 | `interrupted` | `append` | partial assistant text |
| 1318-1322 | `stream_paused` | `append` | `{role:'paused_draft'}` |

Plus the streaming row, which never enters the store at all: `SessionTab.jsx:248-256` appends `{role:'assistant', is_streaming:true}` to the rendered list, and `AssistantContent` (`MessageBubble.jsx:305-353`) gives it a plain-text fast path because `ReactMarkdown` re-parses the whole document per frame.

Everything in this pipeline is **server-authoritative and reconciled**: a `replace` overwrites the list, and the only local survivors are `client_only` rows appended to the tail (`useStore.js:484-486`) and the two image fields rescued by `preserveImageAttachments` (`useStore.js:186-215`, comment `:160`: "ONLY the two image fields are rescued. Nothing else is.").

### 1.2 Pipeline B — the worker stream (client-adapted rows)

```
worker subprocess → bridge → WS `worker:*`  → SessionTab.jsx ~1191-1230 (single fall-through)
  → onWorkerEventRef.current(sid, msg)                       → raw event appended to App state
  → App.jsx:820-851  dedupe #1  evtKey = type + timestamp + instance + '|tc' + tool_call_id
  → WorkerOutputPanel.jsx:275-292 filter by worker_name + instance_id/label
  → WorkerOutputPanel.jsx:380-387 dedupe #2  makeDedupKey(type, timestamp, tool_call_id)
  → adaptWorkerEvent(evt)                                    adaptWorkerEvent.js:212
  → mergeToolMessages(prev, msg, seq)                        adaptWorkerEvent.js:104-150  (_seq ordering)
  → <div key={msg._id || ts+'_'+event+'_'+idx}><MessageBubble .../></div>   WorkerOutputPanel.jsx:859-867
```

Key properties, all evidence-backed:

- **The leaf renderer is shared.** `MessageBubble` has exactly two production call sites: `ChatPanel.jsx:185` and `WorkerOutputPanel.jsx:867`.
- **The row shaper is not.** `adaptWorkerEvent` builds the row a worker event becomes; the chat gets its rows pre-shaped by Python.
- **Two dedupers, both heuristic.** `App.jsx:834-837` dedupes on `type + timestamp + instance + tool_call_id` and deliberately only blocks *renderable* duplicates (`:839-848`); `WorkerOutputPanel.jsx:44-70` canonicalises event names first (`worker_message|final_response|assistant_message → 'final_response'`, `token_warning|system_notification → 'system_notification'`) because "both backend paths are the same logical warning". The chat needs neither: its ids come from the server.
- **Ordering is invented.** Worker rows get `_seq` from the array position at fold time (`:558-578`); chat rows keep the server's order.
- **A worker result row is sometimes a call row.** `adaptWorkerEvent.js:~308-340`: `role: pairedId ? 'tool_call' : 'tool_result'` — the result *becomes* the bubble when it can be paired, which is a different fold contract from the chat's `foldToolPair` (which keeps the call and puts the outcome in `result`).
- **Unknown events are typed, not dropped, on the worker side** (`'Unknown event: ' + type`, `adaptWorkerEvent.js:21`), while an unknown *chat* event hits `SessionTab.jsx:1375` and dies with `console.warn('[SessionTab] Unknown event type:')`.

### 1.3 Why the fork exists (rationale reconstructed from code + comments)

Three real forces, each of which made the local choice correct:

1. **Persistence.** Chat rows *are* the stored conversation; worker events are stream frames that are never persisted. A transcript must render a **reconciled history** (last write wins, folds collapse, terminal cards win); a worker panel must render a **log** (append-only, phases must collapse but nothing may be lost).
2. **Delivery shape.** Chat history arrives as a whole list (`replace`/`prepend`); worker events arrive one at a time with no ordering key from the server, so the client stamps `_seq`. The store documents that it must *not* reuse the worker merge for this reason: `useStore.js:62-90` — "that helper stamps the caller's `_seq` counter onto every row it appends or merges (a `WorkerOutputPanel` ordering artifact; chat rows must stay exactly the server's shape)".
3. **Terminal rows.** In the chat, an answer/question card must never be folded into a tool bubble (`useStore.js:143-150`, `adaptWorkerEvent.js:117-119`), because `is_final` is the render switch for the final card. In the worker log every phase has the same role, so collapsing start→call→result is safe.

So the fork was not laziness. It is the cost of having **no row type**: with no shared model, "correct for a log" and "correct for a transcript" could only be expressed as two implementations.

### 1.4 What the fork costs today

| concern | chat (`foldToolRows`) | worker (`adaptWorkerEvent` + `mergeToolMessages`) |
|---|---|---|
| identity | array **index** (`ChatPanel.jsx:185`); rows carry **no id** | `_id` from event/`tool_call_id`, `_seq` |
| dedupe | one (`foldToolRows`), id-based | three layers (App `evtKey`, panel `makeDedupKey`, fold) |
| order | server order | client `_seq` |
| fold contract | call row owns `content`, outcome moves to `result` | result row *is* the bubble when paired |
| terminal cards | yes (`is_final` → `final-markdown`) | no final card, `is_final` only via `response_type` |
| copy affordance | `msg.content` (raw) | inherited from `MessageBubble`, same flaw |
| unknown event | console warning, dropped | `'Unknown event: …'` row |
| re-render cost | memo per bubble | **whole event list re-adapted on every render** (`WorkerOutputPanel.jsx:840-870`, no memo) |

The identity row is the expensive one. Because chat rows have no id, `ChatPanel` keys by position, so (i) `MessageBubble` re-uses a component instance for a *different* message after a prepend or a replace, which is why the thinking-block disclosure is a content-prefix heuristic (`MessageBubble.jsx:307-319`, comment: "a user can collapse it, and that choice must survive the rest of the stream — but NOT leak onto a different message"), and (ii) a collapsed block silently re-opens whenever a `conversation_changed` replace changes the text. Every one of those workarounds disappears the day rows carry ids.

---

## 2. Component map (as-is)

`components/chat/` holds only three non-test files — `MessageBubble.jsx` (673 L), `adaptWorkerEvent.js` (660 L), `workerEventRouting.js` — i.e. the shared leaf and the adapters, while `ChatPanel.jsx` (215 L) and `WorkerOutputPanel.jsx` (942 L) live at `components/` root. That layout is itself the diagnosis: the two *panels* were never meant to share, only the leaf was.

`MessageBubble.jsx` internals (all line ranges verified):

| lines | symbol | note |
|---|---|---|
| 24-40 | `CopyButton` | clipboard + `✅` for 1500 ms |
| 44-54 | `ROLE_STYLE` | role → css class + human label |
| 57-72 | `TruncatableContent` | `useState(false)`, `TRUNCATE_LENGTH = 500`, show more/less — **no copy** |
| 75-83 | `SummaryContent` | summary tool result |
| 86-~120 | `ToolCallContent` | parses `content` as `{name, arguments}` JSON, `<details open>` |
| 147-171 | `parseToolArguments` | depth-limited decode |
| 205-221 | `UndecodableArguments` | explicit error object render |
| 223-~294 | `RespondToolCallContent` | `reportOpen` local state (226), default closed |
| 305-353 | `AssistantContent` | streaming fast path; `reasoningOpen` heuristic (317-319) |
| 378-405 | `SYSTEM_NOTICE_WRAPPERS`, `stripSystemNoticeWrapper`, `SystemNoticeText` | strips `[System Notice:`…, keeps raw in `title` |
| 433-497 | `MessageImages` | durable image src rescue |
| 500-537 | `finalCardText`, `unwrapToolCallEnvelope` | `FINAL_TEXT_FIELDS` |
| 539-604 | `MessageContent` | the one role switch |
| 607-636 | `MessageBubble` | `React.memo` + sender row + `CopyButton` (631) |
| 638-663 | memo comparator | field-by-field, includes `is_streaming`, `images`, `localImagePreviews` |

Short-circuits before the switch (`MessageBubble.jsx:541-560`): `is_summary` → `SummaryContent`; `is_final` → `final-markdown` (ReactMarkdown). Role switch (`561-603`): `assistant`, `tool_call` (+ paired `result` under the args), `tool_result`, `system`, `paused_draft`, default (+ `MessageImages`).

---

## 3. The four complaints, traced to layers

### 3.1 "No copy button on some responses" — copy is defined over the model, not the view

`CopyButton` has exactly **two** usage sites in the whole frontend:

- `MessageBubble.jsx:330` — inside `<summary className="reasoning-summary">`, copying `msg.reasoning_content` only.
- `MessageBubble.jsx:631` — the sender row, copying `copyText` = `reasoning_content + '\n\n---\n\n' + content` (`:625-627`).

Nothing else is copyable: tool-result text (`TruncatableContent`), `SummaryContent`, `SystemNoticeText`, the final card's markdown, the Respond report chip, and every worker row that is not the sender row. Worse than absent: **the one copy that exists copies `msg.content`, which is not what is displayed.** For a folded tool call `content` is the `{"name":…,"arguments":…}` envelope while the outcome lives in `msg.result`, so copying a tool bubble yields the envelope and silently omits the result. Copy must be a property of what is *drawn*; today it is a property of the server's `content` field.

### 3.2 "Infinite hover boxes" — there is no tooltip system, only native `title`

Zero matches for `tooltip`, `data-tip`, `popover`, `[title]` in any `*.css`; all hovering hint is the browser's native `title=` attribute. The pathological one is `MessageBubble.jsx:398-405`:

```jsx
<p className="system-text" title={text === content ? undefined : content}>{text}</p>
```

The **entire raw notice** — wrappers, tool chatter, whatever the backend sent — becomes the native tooltip, with no length bound and no dismiss affordance; a native tooltip disappears only when the pointer leaves, which is exactly the "infinite hover box" symptom. The other 40+ `title=` sites (`WorkerOutputPanel.jsx:740,803,882`; `WorkerManagementPanel.jsx`; `SessionTab.jsx:1509-1618`; …) are short labels and benign.

Rule for the redesign: **hover may never be the only path to information**, and no unbounded string may be handed to `title`.

### 3.3 "Thinking blocks open by default" — baked into a heuristic because there is no preferences layer

`AssistantContent` (`MessageBubble.jsx:317-319`):

```js
const [collapsedText, setCollapsedText] = useState(null)
const reasoningOpen = collapsedText === null || !reasoningText.startsWith(collapsedText)
```

Default open, no prop, no `localStorage`, no setting; the prefix comparison exists only to keep the collapse from leaking onto the next message when the list is re-keyed by position. A collapse is lost on tab switch, on reload, and on any `conversation_changed` replace that changes the text. `RespondToolCallContent.reportOpen` (`:226`) has the same shape (default closed).

There is **no settings/preferences module anywhere**: no `useSettings`, no `matchMedia`, no view-preference store. The complete set of persisted UI values is eight unrelated `localStorage` keys (`tm.sessionTabs.*`, `tm.workerPanels.*`, `config-panel-width:<sid>`, `tm.workspace.local.<id>`, `thoughtmachine_last_workspace`, `thoughtmachine_last_mode`, `activeSessionId`, `lastSessionMode`). "Show thinking collapsed by default" has nowhere to live.

### 3.4 Notices that outlive their relevance — five surfaces, no lifecycle

| surface | where | lifecycle |
|---|---|---|
| in-transcript notice | `status_message` → `client_only` system row (`SessionTab.jsx:941-958`) | styled ephemeral (`styles.css:672-677`) but **never expires**; dies only when something else re-broadcasts a `replace` |
| session error banner | `SessionTab.jsx:1566-1584` | dismissible (`✕`) or `Start New Session` |
| backend / docker banners | `App.jsx:1251-1287, 1346-1382` | dismissible |
| vault banner | `VaultHealthBanner.jsx:46-76` | severity-driven |
| composer notices | `QueryBar.jsx:82-85, 481-493` | `role="status"`, no TTL |
| **`runtimeNotices`** | store slice `useStore.js:236, 577-590`; written `SessionTab.jsx:788-791` | **dead channel** — no component reads it; the writer's own comment says "no render here (the addendum panel is a later slice)". Tier-2 addendum rejections are invisible today. |

So "infinite" is literal: a `client_only` notice has no timer and no dismiss control, and in a quiet session it stays until the next `conversation_changed`.

---

## 4. Proposal A — one transcript model (`Row` + `Block`)

### 4.1 The row shape

```ts
Row = {
  id: string           // stable, never a position: server row id, or `c-<uuid>` for client-only
  source: 'chat' | 'worker'
  role: 'user'|'assistant'|'system'|'tool'|'paused_draft'
  kind: 'message'|'tool'|'card'|'notice'
  blocks: Block[]      // ordered: what is DRAWN
  state?: 'streaming'|'final'|'paused'|'error'
  meta?: { toolCallId?, toolName?, seq?, ephemeral?: true, ttlMs? }
}

Block =
  | { type:'markdown', text }        | { type:'pre'|'code', text, lang? }
  | { type:'reasoning', text }       | { type:'args', name, arguments }
  | { type:'outcome', ok, text }     | { type:'image', src, mediaType }
  | { type:'notice', level, code, text }
  | { type:'chip', label, action }
```

`copyTextOf(block)` and `collapsible(block)` are defined **per block type**, so a new block cannot be added without deciding both. That single rule is what makes copy universal: it is not a component that has to be remembered, it is a property the type system forces.

### 4.2 One fold, two adapters

- `buildRows(source)` — chat: a pass-through of the server payload (the server already emits `role`/`tool_call_id`/`is_final`); worker: today's `adaptWorkerEvent` rewritten to emit `Row`+`Block` instead of `{role, content}` strings.
- `foldRows(prev, incoming)` — one function with the union of today's rules: upsert by `id`/`meta.toolCallId`; terminal `kind:'card'` rows never fold; a paired call+outcome collapses to `kind:'tool'` with `blocks:[args, outcome]`; a worker phase sequence collapses the same way; order is `seq` when present, array order otherwise.
- The chat's `useStore.js:62-90` objection dissolves: if worker rows carry a stable `id`, stamping `_seq` is no longer an "ordering artifact" that pollutes the server's shape — it becomes a declared `meta.seq` field that the fold sorts on.

### 4.3 One renderer

```
<Transcript rows>
  └ <Row id={row.id}>
      ├ <Block .../>            per block, in order
      └ <RowActions>            copy-all, collapse-all, permalink, timestamp
    <BlockActions>              copy / expand / collapse — per block, always present
```

`ChatPanel` and `WorkerOutputPanel` become two configurations of the same `<Transcript>` (worker adds a phase filter and a live indicator; chat adds pagination and stick-to-bottom). `MessageBubble` survives as the *message* renderer inside `<Row>`, so the migration is incremental rather than a rewrite.

### 4.4 Identity

The server must ship an `id` per row. Until it does, the client can synthesise `id = role + '\0' + tool_call_id + '\0' + content` (exactly the identity `preserveImageAttachments` already uses, `useStore.js:186-215`) — stable across re-renders, and it kills three workarounds at once: index keys, the reasoning prefix heuristic, and the load-more remount.

### 4.5 Preferences

New `store/uiPrefsStore.js`, persisted as `tm.uiPrefs.v1`:

| key | default | why this default |
|---|---|---|
| `thinking` | `collapsed` | the operator's complaint; `open` and `remember` remain selectable |
| `noticeTtlMs` | `12000` | a notice that cannot outlive its relevance |
| `copyAllBlocks` | `true` | universal copy |
| `density` | `comfortable` | — |
| `autoExpandToolArgs` | `false` | long args are read on demand |

### 4.6 Migration slices (each independently shippable)

1. **S1 — ids and keys.** Synthesised `id` on every row; `ChatPanel` keys by it; delete the reasoning prefix heuristic (collapse becomes `useState` keyed by `id`). Fixes the leak/remount class of bugs with no visual change.
2. **S2 — block model for tool rows + universal copy.** `blocks[]` for `kind:'tool'`; `BlockActions` with `copyTextOf`; the sender-row `CopyButton` copies the row's union of blocks instead of `content`. Fixes "copy gives me JSON" and "no copy on results/summaries/notices".
3. **S3 — `uiPrefs` + thinking default collapsed + notice TTL/dismiss.** No renderer change beyond reading the store.
4. **S4 — worker adapter emits `Row`s; `<Transcript>` replaces both panels' map loops.** Observable change: none expected; this is the point where the fork is gone.

Explicitly **not** to be unified: persistence authority (server stays the source of truth for the chat), and the fact that worker rows are ephemeral (they may stay un-persisted — the panel remains a log view, it just speaks the same shape).

---

## 5. Proposal B — the signal renderer

### 5.1 Today a signal's surface is decided by the event name, in a 700-line switch

`SessionTab.handleEvent` (`SessionTab.jsx:686`, `switch` at `701`) routes ~35 event types (`state_changed` 702, `permissions_changed` 892, `config_changed` 871, `config_queued` 909, `config_apply_failed` 920, `status_message` 941, `runtime_notice` 783, `interrupted` ~1271, `stream_paused` ~1305, the worker group ~1191-1230, `default` 1375). Consequences visible in the code: `runtime_notice` and `addendum_updated` are stored and never drawn; an unknown type reaches the user only as a console warning; worker lifecycle events (`worker:worker_completed`, `worker:worker_error`, `worker:worker_paused`) all go to the same panel and have no distinct surface; and nothing tells the user that a permission changed while three workers were running.

### 5.2 Classify the signal, derive the surface

Every signal gets `{ severity: 'info'|'warn'|'error', durable: bool, subject }` and the surface follows **from those fields, never from the event name**:

| class | test | surface | examples |
|---|---|---|---|
| **state** | `durable` and it describes *now* | sticky banner, one per subject, cleared by a newer snapshot | paused; stopped; permission drift (`host_bash` banned while a worker expected allow); backend down |
| **event** | `durable` and it describes *then* | in-transcript system row (system-notification role, with copy + permalink) | worker died; worker completed; config applied |
| **ack** | not durable, `info` | toast, TTL 4 s, dismissible | "config queued", "session saved", "permission applied" |
| **audit** | any, always recorded | activity ledger drawer (append-only) | every control event, incl. rejected ones |
| **unknown** | no rule matched | dev-visible `⚠ Unknown signal: <type>` row **plus** the console warning | a new backend event type |

Mapping the operator's three examples: *permission changed* → state banner (while drift exists) + audit entry; *paused* → state banner, replaced by *resumed*; *worker died* → event row in that worker's panel **and** a chat-system row, because the user's question was answered by that worker and its death changes how the answer should be read.

### 5.3 Rules

1. One surface per class; the class is derived from the payload, not the type string.
2. Every surface has a dismissal path; transient surfaces have a TTL; state surfaces are cleared by a newer state, not by a timer.
3. No important information in a native `title` (§3.2).
4. Dedupe on `(type, subject, seq)`, not on `timestamp` — the current `evtKey`/`makeDedupKey` timestamp heuristics are why the same logical warning arrives twice under two names (`WorkerOutputPanel.jsx:44-70`).
5. An unknown type must be visible in dev.
6. A signal that arrives while its panel is unmounted must still be recorded (the ledger), so re-mounting cannot lose it.

### 5.4 Contract required from the backend (see `DESIGN_INNER_SIGNALLING.md`)

```json
{"type":"control_event","id":"evt_01H","seq":412,"ts":"2026-12-03T19:20:00Z",
 "kind":"permission_changed","severity":"warn","durable":true,
 "subject":"session:abc/host_bash","message":"host_bash banned — 3 workers unaffected until next turn",
 "detail":{"from":"allow","to":"banned"}}
```

Plus a **state snapshot on connect** (`{paused, workers: [...], permission_drift: [...]}`), because a banner that only ever arrives as a delta is lost on reload — the same failure the mailbox discussion on the backend side is about.

---

## 6. Acceptance criteria

These are written to be testable without naming an implementation:

1. Every rendered block exposes a copy action whose text equals what is drawn for that block (folded tool call → envelope **and** outcome, not envelope only).
2. No user-relevant string is reachable only through a native `title`.
3. A notice row has either a dismiss control or a TTL; a `client_only` row can never persist indefinitely by omission.
4. Thinking visibility follows `uiPrefs.thinking` and survives reload, tab switch, a `prepend`, and a `conversation_changed` replace.
5. Re-keying or re-ordering the transcript does not close an open disclosure, and does not re-render a row whose content did not change (assert on render counts).
6. Both pipelines emit rows that validate against one schema test; the same JSON fixture rendered as `source:'chat'` and `source:'worker'` produces the same DOM structure.
7. Every control signal lands in exactly one of the five surfaces, and an unmatched signal is visible in dev.
8. An unmounted-then-remounted panel shows the signals that arrived while it was gone.

---

## 7. Risks and open questions

- **Server dependency.** Criteria 1, 5 and 6 want row `id`s; criterion 7 wants `control_event` + a snapshot. Until the backend doc lands, S1 can ship with client-synthesised ids (§4.4).
- **Refactor vs whack-a-mole.** The operator has live bugs in flight. S1 and S3 are small and independent; S2 is the first real refactor; S4 is the risky one and should be scheduled deliberately, not bundled.
- **Performance.** `WorkerOutputPanel` re-adapts the entire event list on every render (`:840-870`). Any measurement of S4 must record this number before and after; a regression here would be invisible until a long worker run.
- **Build coupling.** A frontend change is not live until `vite build` refreshes `web_ui/frontend/dist/`. This audit session had no shell, so nothing was built and no bundle was produced; the `dist/` in the working tree was **not** touched.
- **Line numbers drift.** The `~`-marked anchors above are the ones not re-read line-by-line; re-check before quoting them in a patch.

---

## Appendix A — evidence index

`store/useStore.js:62-90` (fold rationale), `:95-100` (`carriesTerminalRenderFlag`), `:106-126` (`foldToolPair`), `:130-157` (`foldToolRows`), `:186-215` (`preserveImageAttachments`), `:228-238` (`initialState`), `:236` + `:577-590` (`runtimeNotices`), `:472-504` (`receiveConversationChanged`).
`components/SessionTab.jsx:686` (`handleEvent`), `:701` (switch), `:795-852` (`conversation_changed`), `:941-958` (`status_message`), `:783-792` (`runtime_notice`), `:1375` (unknown type), `:1566-1584` (error banner).
`components/ChatPanel.jsx:184-186` (index keys), `:68-133` (append/prepend scroll logic).
`components/WorkerOutputPanel.jsx:44-70` (`makeDedupKey`), `:275-292` (worker filter), `:380-387` (dedupe filter), `:543-556` (key registration + bailout), `:558-578` (left fold), `:840-870` (adapt + render, no memo), `:859-867` (row key).
`components/chat/adaptWorkerEvent.js:104-150` (`mergeToolMessages`), `:212` (default adapter), `:264-286` (tool_call row), `:~308-340` (tool_result row), `:565` (`isWorkerEventRenderable`).
`components/chat/MessageBubble.jsx:24-40` (`CopyButton`), `:57-72` (`TruncatableContent`), `:86-120` (`ToolCallContent`), `:305-353` (`AssistantContent`), `:317-319` (`reasoningOpen`), `:398-405` (`title={content}`), `:539-604` (role switch), `:625-631` (copy text), `:638-663` (memo).
`App.jsx:820-851` (event dedupe). `styles.css:345-357` (copy hover), `:672-677` (ephemeral).

## Appendix B — inventory

`components/`: ~113 files incl. tests. Chat-relevant: `ChatPanel.jsx` (215 L), `SessionTab.jsx` (1684 L), `WorkerOutputPanel.jsx` (942 L), `WorkerPanelArea.jsx`, `StatusBar.jsx`, `TabBar.jsx`, `QueryBar.jsx`. `components/chat/`: `MessageBubble.jsx` (673 L), `adaptWorkerEvent.js` (660 L), `workerEventRouting.js`. `store/`: `useStore.js` (616 L), `workspaceStore.js`, `sessionTabsStore.js`. `hooks/`: `useStickToBottom.js`. Absent by design today: any settings/preferences module, any toast/notification centre, any tooltip component, any row-id scheme.
