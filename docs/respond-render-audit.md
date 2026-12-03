# Respond render audit: why answers show up as tool-call JSON

## 1. Verdict

The chat transcript has two independent encoders of the same fact and no single owner
of "what is the answer". The backend never writes an answer field: the Respond
payload survives only as (a) the `content` string of a `role: "tool_call"` row,
which is `json.dumps({"name": ..., "arguments": ...})` produced by
`web_ui/backend/message_display.py:26`, and (b) the `content` of the matching
`role: "tool_result"` row, which is the raw tool output. The frontend then has to
re-derive prose from a JSON envelope, and every bug below is a different way that
re-derivation fails: the envelope is printed verbatim, its inner strings are printed
re-escaped, or the terminal-card path and the call-card path both fire for the same
event. Nothing in the pipeline is "one bug"; it is a contract that only exists on
the frontend side. Verified by reading every cited line (deltas listed in section 11).

## 2. The wire contract, and the two fingerprints that identify it

`web_ui/backend/message_display.py` is the single owner of the tool-call wire format.
Its docstring (lines 19-24) states the contract in prose: "exactly
`json.dumps({"name": <tool_name>, "arguments": <arguments>})` with default
`json.dumps` settings: key order `name` then `arguments`, `ensure_ascii` left on,
default separators", and warns that "the frontend parses this string as JSON
(`ToolCallContent` / `RespondToolCallContent`), so the format is part of the wire
contract - change it only together with the frontend". The implementation is one
line, `message_display.py:26`:

```python
    return json.dumps({"name": tool_name, "arguments": arguments})
```

Four call sites write rows with `role: "tool_call"`: `web_ui/backend/bridge.py:2859`
(structured `tool_calls`, current format), `web_ui/backend/bridge.py:2879` (legacy
`[Tool call: N(args)]` text fallback), `web_ui/backend/session_manager.py:738` and
`web_ui/backend/session_manager.py:758` - the same two shapes in the other producer.
`bridge.py` and `session_manager.py` are copy-paste twins here; the live offset is
119-121 lines depending on the region, not a single constant.

Because the encoding is default `json.dumps`, two byte-level fingerprints in any
screenshot or dump identify the producer beyond doubt:

1. Spaces after `,` and `:` (`", "`, `": "`) - Python's default separators, not
   `JSON.stringify`, which emits `,`/`:` with no spaces.
2. A literal `\u2014` sequence wherever the model wrote an em dash - `ensure_ascii`
   is on, so non-ASCII is escaped on the wire and stays escaped if anything
   re-stringifies the already-encoded string.

Sibling encoders exist that do NOT produce this shape and must not be confused with
it: `llm_providers/anthropic_provider.py:371` and `:375`,
`llm_providers/tool_converter.py:152` and `:157`, and
`agent/core/agent.py:2061` (`raw_arguments = json.dumps(canonical.arguments or {})`).
Those build the *provider-facing* `function.arguments` string; the envelope in
section 2 is built later, at display time, from that string. A `\n4:`-style escape
seen in a rendered card is therefore an envelope-level artefact, not a provider-level
one (section 8, O2).

## 3. Row sequence for one Respond turn

Numbered as the code executes, in `bridge.py` (identical structure at
`session_manager.py` +119/-121):

R1. `bridge.py:2825` - `if role == "assistant" and msg.get("tool_calls"):` enters the
    structured branch. `:2830` `if _respond_envelope_name(assistant_msg.get("content"))
    not in ALL_RESPOND_NAMES:` and `:2831` `if assistant_msg.get("content") or
    msg.get("tool_calls"):` decide whether the assistant message is also echoed as a
    text row; `:2832` records `echo_index`, `:2833` appends the echo.
R2. `bridge.py:2852-2856` parses the provider's `function.arguments` string; if that
    parse fails, `:2856` sets `args_obj = args_str` - a **string** is passed on as the
    envelope's `arguments`.
R3. `bridge.py:2857-2863` appends the call row: `role: "tool_call"`, `content:
    tool_call_display_content(tool_name, args_obj)` (`:2859`), `tool_call_id` from
    the provider id or a synthetic `legacy:<i>:<j>:<name>`, and `is_final: False`
    hardcoded at `:2861`.
R4. `bridge.py:2905-2911` - when the matching `tool_result` arrives, the echo row is
    dropped if its text equals the result text (whitespace-insensitive);
    `:2948-2949` performs the drop at the end.
R5. `bridge.py:2913-2918` - if the call that produced this result was a Respond name,
    the result row gets `is_final = True` (`:2914`) and `pending_final_assistant =
    True` (`:2915`); SummarizeTool results get `is_summary` (`:2917-2918`).
R6. `bridge.py:2922-2930` - the next plain assistant message: empty content is
    skipped (`:2925-2926`), and `apply_final` (set from `pending_final_assistant`)
    stamps `is_final = True` (`:2928-2929`).
R7. `bridge.py:2936-2946` - post-pass: `is_system_notice_text` tagging (`:2939`),
    then `setdefault` for `is_system_notification`, `is_final`, `response_type`.

Two consequences matter downstream. First, nowhere between `bridge.py:2800` and
`:2960` is an `answer`, `result`, `message` or `text` field written: the answer text
exists only inside R3's envelope `content` and R5's result string. Second, R5 and R6
can mark **two** rows terminal for one Respond turn (the `tool_result` row and the
following assistant row), which is the structural cause of the duplicate cards in
section 5.

## 4. The operator's three live observations, mapped to code

**Observation 1 - "the FINAL card printed the raw `{"name": "Respond", "arguments":
...}` envelope".** The final-card path is `MessageBubble.jsx:507` `if (msg.is_final)`
-> `:508` `finalCardText(msg)` -> `:509` `if (finalText !== null)` render as markdown.
`finalCardText` (`:481-495`) builds its candidate list per role: for `role ===
"tool_call"` only `FINAL_TEXT_FIELDS` (`:458`, `['answer', 'result', 'message',
'text']`) - notably **not** `msg.content` (`:483-485`); for every other role
`[msg.content, ...FINAL_TEXT_FIELDS]`. Then `:489` `unwrapToolCallEnvelope(text)` and
`:490` `if (unwrapped === undefined) return text` - i.e. any text that fails the
strict envelope test is printed verbatim as the answer. `unwrapToolCallEnvelope`
(`:461-472`) returns `undefined` for "not an envelope" **and** for "an envelope whose
`arguments` is not an object" (`:468-469` demands exactly two keys, a string `name`,
and an object `arguments`), so a string-typed `arguments` (R2) converts directly into
"print the raw JSON as the answer". The loop at `:486` therefore only ever inspects
the first non-empty candidate, which is why the header label and the body disagree:
`MessageBubble.jsx:571-576` computes `isFinalCard` (label `🎯 Final`, `:49`) with the
same `finalCardText` test, so a `tool_call` row with `is_final` and no payload fields
is labelled `Tool Call` and falls through to `:522-535`, while an `assistant` row
carrying the envelope *is* labelled `🎯 Final` and prints it raw. Which of the two
shapes occurred is open question O1 (section 8).

**Observation 2 - literal `\n4:` / `\n5:` and `\u2014` inside the card.** This is
D1b: when the provider's `arguments` string does not parse (R2, `bridge.py:2856`),
the raw **string** is placed into the envelope, and `message_display.py:26` escapes
it a second time. `ToolCallContent` (`:84-122`) then does `JSON.parse(content)`
(`:88`), leaving `args` as a string, and prints `JSON.stringify(args, null, 2)`
(`:98`) - i.e. the inner JSON with `\n`, `\"` and `\u2014` visible as literal escape
text. The cap (`MAX_LINES = 5`, `:85`, `:100-105`) truncates the visible damage to
five lines, and the `truncated` flag set at `:102` is never read. The file's own
comment at `:124-140` documents this exact failure ("`arguments` can reach the client
as a *string containing an encoded JSON document* ... shows the escapes literally
(`\"content\":`, `\n`, `\u2014`)"), and `parseToolArguments` (`:147-161`, depth 2) is
the decoder written to fix it - but its only call site is `:201`, inside
`RespondToolCallContent`. Every non-Respond tool goes through `ToolCallContent`,
which never decodes (section 5, D1b).

**Observation 3 - the answer appeared twice, once under `Tool Call` and once under
`🎯 Final`.** D2b: R3 emits the call card and R5 emits the terminal result card for
the same turn, and both are legitimate rows. `RespondToolCallContent` (`:189-252`)
renders `arguments.content` through `ReactMarkdown` at `:216-217`, so the call card
*already reads as the answer*; the result card prints the same prose again via
`:509-517`. The fold guard (`useStore.js:143`) prevents the two rows from merging but
nothing suppresses one of them.

## 5. Defect taxonomy

**D1a - envelope printed raw.** `finalCardText` returns the untouched `text` (`:490`)
whenever `unwrapToolCallEnvelope` returns `undefined`; that value conflates "this is
not an envelope at all" with "this is an envelope I could not decode", so malformed
data degrades to "show the user the JSON". Reachable for any non-`tool_call` row whose
`content` looks like an envelope but is not strictly shaped, and for a `tool_call` row
only via a `result`/payload field that itself holds an envelope.

**D1b - string-typed `arguments`.** Root cause `bridge.py:2856` (`args_obj = args_str`,
twinned at `session_manager.py:735`); amplifier `message_display.py:26` (double
escape); victim `MessageBubble.jsx:88-98` (`JSON.parse` then `JSON.stringify` of a
string). Live for every non-Respond tool because the decoder at `:147-161` is wired
only into the Respond renderer (`:201`).

**D1c - the previous fix could not fire.** Commit `bc791c4f` ("#555") wired
`unwrapToolCallEnvelope` into `finalCardText` only. For `role === "tool_call"` the
candidate list excludes `msg.content` (`:483-485`), so the unwrapper never sees the
row that actually holds the envelope; it only ever runs on rows that already had an
answer field. The strict test at `:468-469` additionally rejects the D1b shape, so the
fix is inert precisely in the two cases it was written for.

**D2a - blank assistant echo.** `bridge.py:2831` appends the echo when `content` **or**
`tool_calls` is truthy, so a message with empty `content` still produces a text row
(same shape at `session_manager.py:712`). The R6 empty-content skip (`:2925-2926`)
does not apply, because that branch only runs for messages without `tool_calls`.

**D2b - one Respond turn, two answer cards.** Sections 3 (R3/R5) and 4
(observation 3). The two rows carry different `role`s and different labels, which is
why the duplication does not look like duplication to the operator.

**D2c - `is_final` grafted onto the envelope row.** `foldToolPair` (`useStore.js:106-126`)
starts from `{...base}` and then overlays **every defined key** of the incoming row
(`:108-110`), including `is_final` and `response_type`, and then forces
`content = callRow.content` and `role = 'tool_call'` (`:114-116`). The guard at `:143`
(`carriesTerminalRenderFlag`, `:96-100`) is the only thing preventing a merged row
whose `content` is an envelope and whose `is_final` is true. `adaptWorkerEvent.js`
(`:76`, `:82-86`, `:111-119`) has the same guard and **no** idempotent de-dupe, so a
re-broadcast of the same terminal row appends a second copy on the worker panel while
`useStore.js:144-148` collapses it on the chat panel.

**D3 - notification rows.** Section 6.

**D4 - missing affordances.** Section 7.

## 6. Notifications: three encodings, two transports, no inbound worker path

Three encodings coexist. `agent/core/message.py:17` defines
`SYSTEM_NOTIFICATION_PREFIX = '[SYSTEM NOTIFICATION]'`; `:22` defines
`SYSTEM_NOTICE_PREFIX = '[System Notice:'`; `:48` `make_system_notice(text, *, kind,
**metadata)` builds the second family as `role='user'`, `content=f'{SYSTEM_NOTICE_PREFIX}
{text}]'`, `is_system_notification=True`, plus
`metadata={'warning_id': ..., 'system_notice': True, 'kind': kind, **metadata}`
(`:58-62`). The factory is bypassed by hand-written literals in at least:
`agent/core/agent.py:953-955` (config updated), `:1387-1388` (token warning buffered),
`:1850-1855` (time warning), `:1872-1873` (turn warning), `:1888-1889` (token
warning), `:2078-2079` (token warning mid-turn), `:2212`, `:2233`, `:2248`, `:2261`
(provider / rate-limit / unexpected errors), `:2745-2747` and `:2788-2793` (context
summarised); `agent/presenter/agent_presenter.py:104`, `:122`, `:141`, `:178`,
`:197`, `:227`; `agent/controller/__init__.py:773` and `:809`. Those literals set
`is_system_notification=True` but **no** `kind`, so the only predicate that unifies
both families is `is_system_notice_text` (`message.py:66-68`), and severity cannot be
derived from `kind` for most rows - which is why a neutral "Worker status: paused"
is styled as an error.

Two transports, both outbound from an agent to the UI. Transport 1 is the main agent
pull: `bridge.py:3760-3775` `_map_and_emit` syncs the conversation whenever
`conversation_version` changes, and `bridge.py:2939` tags `is_system_notification` in
`_normalize_for_frontend` using `is_system_notice_text`;
`bridge.py:3756` returns `False` for any row that is not a notice. Transport 2 is
worker-to-UI only: `tools/workspace/worker_thread.py:746-755` publishes
`system_notification` (message truncated to `[:500]`, `:753`), which the bridge
subscribes to at `bridge.py:1367-1373` and can synthesise as the
`worker:system_notification` envelope with a `[:500]` body
(`bridge.py:1632-1669`, payload at `:1648-1656`).

The permission notice is the clearest asymmetry:
`web_ui/backend/session_routes.py:497` `_PERMISSIONS_CHANGED_KIND =
"permissions_changed"`, `:500-506` builds "Your permissions have been updated.
Current permissions: {compact}. Adjust your plan accordingly.",
`:509-541` `_notify_permissions_changed` resolves `_live_bridges(session_id)` and calls
`bridge.inject_system_notice(text, kind=...)` at `:535`; the whole thing is wrapped in
`except Exception` that logs `WARNING` (`:536-541`). `bridge.py:3573-3614` shows what
happens with no live session: `:3596-3599` logs and `return False`. There is no queue,
no replay on resume, and no fan-out to workers - a paused session silently loses the
notice. Agent config follows the same pattern: `bridge.py:2443` `apply_config` ->
`controller.request_config_update` -> `_pending_config`
(`agent/core/agent.py:786-797`), applied only at `agent.py:1701`, with the visible row
produced at `agent.py:953-955`. Worker config is ack-only
(`web_ui/backend/workspace_routes.py:1729` `handle.update_config`, ack shape
`:1765-1776`; `tools/workspace/worker_runtime_main.py:553-599`).

There is **no** inbound-to-worker notice mechanism at all. The only channels that
write into a worker's history are the seeded initial context
(`worker_thread.py:2028` `initial_context_message`, rendered at `:2041-2046` with
`json.dumps(..., ensure_ascii=True)`, seeded at `:5408`) and the follow-up context
block (`worker_thread.py:7474` `_followup_context_block` ->
`:7526` `_compose_followup_query`). Anything the operator does to a worker mid-turn
either lands on the main agent or nowhere.

Lifecycle notices are turn-gated for the same reason: `agent.py:1577-1585`
(`kind='pause_nudge'`, buffered in `_pending_warnings`), `:1618-1622`
(`kind='resume_notice'`), `:2633-2636` (`kind='stop_notice'`), `:1810-1813`
(`kind='report_required'`). A paused worker therefore emits its notices only when its
next turn starts, which is also why one pause produced three rows: the Respond
payloads written at `worker_thread.py:4867-4870` (`"Worker stopped by user"`) and
`:4905-4908` (`"Worker paused by user"`) render as dashed, low-contrast "worker
paused" text, while the main-side status row renders as an error - two producers, no
de-duplication, severity keyed off the producer rather than the event.

## 7. Panels, affordances, and accumulation

Both panels render the same component but not the same pipeline: `ChatPanel.jsx:185`
uses `MessageBubble` directly on `messages`, while `WorkerOutputPanel.jsx:867` feeds
it rows built by `adaptWorkerEvent.js` (with panel-specific merging and filtering
around `:273-298`, `:380-389` and `:554` - see section 11 for the verification status
of those three anchors).

Client-only rows are resurrected on every server replace. `useStore.js:484-486`
preserves `prev.filter((m) => m && m.client_only === true)` and `:493` appends them
after the folded server payload, so a notice that was supposed to be transient is
never dropped: it survives every `conversation_changed`, in order of appearance.
"Notices hover in the transcript" is accumulation, not CSS - `styles.css` has no
sticky or fixed rule for message rows (the only `position: fixed` / `sticky`
declarations are `:1010`, `:1296`, `:2627`), and `.message-ephemeral`
(`styles.css:672-678`) only adds a dashed border and `opacity: .85`.

There is no cap, no prune and no TTL on any of the four files that own transcript
state: `useStore.js`, `ChatPanel.jsx`, `WorkerOutputPanel.jsx`,
`adaptWorkerEvent.js` contain no `MAX_MESSAGES`/`MAX_ROWS`/`slice(-`/`ttl` construct
(grep, section 11). The transcript grows for the life of the tab, and the worker panel
additionally appends a duplicate terminal row per re-broadcast (D2c).

Copy affordances are thin and wrong for the terminal card. The tree contains exactly
two `<CopyButton>` call sites, both in `MessageBubble.jsx`: `:288` (reasoning body)
and `:589` (row header). The header copies `copyText` (`:582-584`), which is
`msg.reasoning_content + "\n\n---\n\n" + msg.content` or `msg.content` - **never**
`finalCardText(msg)`. So on a terminal card the copy button copies the envelope/empty
content while the body displays the unwrapped answer. There is no copy-command
affordance and no host-run concept anywhere in the frontend; the only persistence of
user preference is ad-hoc `localStorage` (precedents such as `App.jsx:152`, `:155`,
`:171`; `SessionTab.jsx:285`, `:298`; `sessionTabsStore.js:22`, `:34`;
`workspaceStore.js:147`, `:154`), with no settings plumbing to hang a preference on.

The chrome is unconditional: `MessageBubble.jsx:585-590` renders `.message-sender`
with the label and the copy button for **every** row, including rows whose body is
empty (`AssistantContent` at `:301-308` renders `msg.content` through ReactMarkdown
with no empty-body defence, and `:571-575` can label an is_final row `🎯 Final` before
`:508` decides there is nothing to print). Thinking blocks default open:
`AssistantContent` (`:263-312`) derives `reasoningOpen` at `:277`
(`collapsedText === null || !reasoningText.startsWith(collapsedText)`) and applies it
at `:283` `open={reasoningOpen}`, i.e. a fresh or re-keyed bubble shows the whole
reasoning block expanded. The comment at `:265-274` explains why: `ChatPanel` keys
bubbles by array index, so identity is derived from the text being a prefix-extension
of the collapsed text, and any non-prefix change re-opens the block.

## 8. Open questions, with the cheapest way to close them

**O1 - which row shape produced the raw-envelope FINAL card.** Three candidates, all
reachable from the code above: (a) an `assistant` row whose `content` *is* the
envelope (R6, `bridge.py:2928-2929`, with `unwrap` returning `undefined` because the
`arguments` is a string, printed raw at `MessageBubble.jsx:490`); (b) a `tool_call`
row that acquired `is_final` by folding (`useStore.js:108-110`) plus a `result` field
holding an envelope; (c) a `tool_call` row rendered by `ToolCallContent` at `:527`
(header `🛠️ Tool Call`, `:111`) which the operator read as "the final card" because
it appeared where the answer should be. The discriminator is the persisted row itself.

**O2 - whether the `\n4:`/`\n5:` escapes are D1b or a worker-side double encoding.**
Read the same row's `content` in the persisted JSON: if the escaping is already there
before any frontend code runs, the escape happened once on the backend (D1b at
`bridge.py:2856` + `message_display.py:26`); if the persisted `arguments` is an
object and only the rendered card is escaped, the double encode is later.

Both are answered by one dump of the last rows of the persisted session. The
transcript lives under the vault workspace session directory - the sidecar convention
is visible at `web_ui/backend/session_manager.py:310`
(`<vault>/workspaces/<ws>/sessions/<sid>/permissions.json`), i.e.
`~/.thoughtmachine/workspaces/<workspace>/sessions/<session-id>/`, loaded by
`load_session` (`session_manager.py:180`) and written by `save_session` (`:343`) /
`save_open_session` (`:510`). Run this with the session that reproduced the bug
(transcript file name auto-discovered):

```python
python3 - <<'PY'
import glob, json, os
base = os.path.expanduser('~/.thoughtmachine/workspaces')
cands = [p for p in glob.glob(base + '/*/sessions/*/*.json')
         if os.path.basename(p) in ('transcript.json', 'messages.json', 'session.json',
                                    'history.json', 'conversation.json')]
if not cands:                      # fall back: any json holding a message list
    cands = [p for p in glob.glob(base + '/*/sessions/*/*.json')
             if any(k in open(p, encoding='utf-8', errors='replace').read(4000)
                    for k in ('"messages"', '"user_history"'))]
for path in sorted(cands, key=os.path.getmtime)[-1:]:
    blob = json.load(open(path, encoding='utf-8'))
    rows = blob.get('messages') or blob.get('user_history') or blob
    print('FILE', path, 'rows', len(rows))
    for i, row in enumerate(rows[-6:], start=len(rows) - 6):
        c = row.get('content')
        print('---', i, 'role=', row.get('role'), 'is_final=', row.get('is_final'),
              'response_type=', row.get('response_type'),
              'type=', type(c).__name__, 'len=', len(c) if hasattr(c, '__len__') else None)
        print('    raw[:200]=', repr(c)[:200])
        if row.get('role') == 'tool_call' and isinstance(c, str):
            try:
                env = json.loads(c)
                args = env.get('arguments')
                print('    envelope keys=', sorted(env), 'arguments type=', type(args).__name__)
                if isinstance(args, str):
                    try:
                        json.loads(args)
                        print('    arguments is a STRING that parses  -> D1b (double encode)')
                    except Exception as e:
                        print('    arguments is a STRING that does not parse:', e, '-> D1b')
                else:
                    print('    arguments is an OBJECT -> envelope is well formed; look at the renderer')
            except Exception as e:
                print('    content is not JSON:', e)
PY
```

Read the output against section 3: `role=tool_call` + `arguments` as a string means
D1b; `role=assistant` + `is_final=True` + envelope-shaped `content` means O1(a).

## 9. Do not fix it this way

An unpushed branch `fix/respond-final-card-dedup` (commit `1034b46c`, cut from
`bc791c4f`) already exists and is the wrong layer: it suppresses the echo inside
`_normalize_for_frontend` and patches the `pending_final_assistant` leak, with 93
green tests. It cannot fix D1a or D1b, because those are decided in
`MessageBubble.jsx` (`:490`, `:468-469`, `:88-98`), and it re-introduces exactly the
mistake of D1c: patching the producer of a row the consumer mis-reads. Do not push it
until O1 is answered; if O1 turns out to be shape (a), the fix belongs in the renderer
or in a real `answer` field, not in the echo logic.

## 10. Suggested fix order

1. Answer O1/O2 with the dump in section 8. No code change before that.
2. Make `unwrapToolCallEnvelope` distinguish "not an envelope" from "envelope I could
   not decode" (separate sentinel at `MessageBubble.jsx:461-472`), and remove the
   `:490` decision to print undecodable text verbatim.
3. Wire `parseToolArguments` into `ToolCallContent` as well (`:88-98`), and make
   `bridge.py:2856` / `session_manager.py:735` stop passing a string through as
   `arguments` - or normalise it at `message_display.py:26` so the wire format has one
   shape.
4. Decide the ownership of the answer field: either the backend writes an explicit
   `answer` on the terminal row (then `FINAL_TEXT_FIELDS` becomes the only source and
   D1a/D1c disappear), or the frontend treats `tool_result` as the only terminal row
   and stops emitting two cards (D2b).
5. Only then the notice work (D3): one factory, a mandatory `kind`, a queue/replay for
   `inject_system_notice` (`bridge.py:3596-3599`), and an inbound worker channel.
6. Affordances (D4): copy the rendered text (`finalCardText`) not `copyText`,
   collapse thinking by default, and cap or age out client-only rows
   (`useStore.js:484-493`).

## 11. Verification status of every citation

All line numbers below were read in this workspace at the time of writing. Deltas and
unverified items are called out explicitly.

Verified exactly: `web_ui/backend/message_display.py:19-24`, `:26`;
`web_ui/backend/bridge.py:2825`, `:2830-2833`, `:2850-2851`, `:2852-2856`,
`:2857-2863`, `:2879`, `:2905-2911`, `:2913-2918`, `:2922-2930`, `:2936-2946`,
`:2948-2949`, `:3573-3614`, `:1367-1373`, `:1632-1669`, `:2443`, `:3756`, `:3760-3775`;
`web_ui/backend/session_manager.py:712`, `:735`, `:738`, `:758`, `:180`, `:310`,
`:343`, `:510`; `agent/core/message.py:17`, `:22`, `:48`, `:58-62`, `:66-68`;
`agent/core/agent.py:786-797`, `:953-955`, `:1387-1391`, `:1577-1585`, `:1618-1623`,
`:1701`, `:1709`, `:1810-1813`, `:1850-1855`, `:1872-1873`, `:1888-1889`, `:2057-2062`,
`:2078-2079`, `:2212`, `:2233`, `:2248`, `:2261`, `:2633-2637`, `:2745-2747`,
`:2788-2793`; `agent/presenter/agent_presenter.py:104`, `:122`, `:141`, `:178`, `:197`,
`:227`; `agent/controller/__init__.py:773`, `:809`;
`web_ui/backend/session_routes.py:497`, `:500-506`, `:509-541`, `:535`;
`web_ui/backend/workspace_routes.py:1729`, `:1765-1776`;
`tools/workspace/worker_runtime_main.py:553-599`;
`tools/workspace/worker_thread.py:746-755`, `:2028`, `:2041-2046`, `:5408`,
`:7474`, `:7526`, `:4867-4870`, `:4905-4908`; `llm_providers/anthropic_provider.py:371`,
`:375`; `llm_providers/tool_converter.py:152`, `:157`;
`web_ui/frontend/src/components/chat/MessageBubble.jsx:42-52`, `:84-122`, `:147-161`,
`:184-187`, `:189-252`, `:263-312`, `:458`, `:461-472`, `:481-495`, `:497-518`,
`:519-535`, `:571-576`, `:581-584`, `:585-593`;
`web_ui/frontend/src/store/useStore.js:96-100`, `:106-126`, `:131-155`, `:484-486`,
`:493`; `web_ui/frontend/src/components/chat/adaptWorkerEvent.js:76`, `:82-86`,
`:104-125`; `web_ui/frontend/src/components/ChatPanel.jsx:185`;
`web_ui/frontend/src/components/WorkerOutputPanel.jsx:867`;
`web_ui/frontend/src/styles.css:641-648`, `:651-663`, `:672-678`, `:2119-2121`, `:1010`,
`:1296`, `:2627`.

Deltas from the working notes this document was built from (the notes were wrong, the
code above is the truth):
- `FINAL_TEXT_FIELDS` is defined at `MessageBubble.jsx:458`, not around `:488-489`.
- `MessageBubble.jsx` is 626 lines and `useStore.js` 617 lines (notes said 625 / 616).
- `bridge.py` and `session_manager.py` are not at a constant offset; the same block
  sits at `:2830` / `:711` (119) but at `:2857` / `:736` (121).
- The in-code comment at `MessageBubble.jsx:130` cites `session_manager.py:686` /
  `bridge.py:2737`; the real lines are `session_manager.py:735` / `bridge.py:2856`.
- `finalCardText`'s loop at `:486` is not dead: it inspects the first non-empty
  candidate and returns from it unconditionally, which is why one row can never
  consider a second field.
- The earlier claim that the chat path lacked the terminal-row guard was wrong:
  `useStore.js:143` has it and is strictly better than `adaptWorkerEvent.js:117`,
  which has the guard but no idempotent de-dupe (`useStore.js:144-148`).

UNVERIFIED (stated in the notes, not confirmed line by line here):
`tools/workspace/worker_runtime_process.py:1087` (line 1087 is an unrelated
`except BaseException` around an `on_result` reporter - the worker config ack tier is
not at that line); `WorkerOutputPanel.jsx:273-298`, `:380-389` and `:554` (only `:867`
was confirmed, and the file lives at `web_ui/frontend/src/components/`, not under
`components/chat/`); the exact commit hash `1034b46c` and the 93-test count for the
parked branch (taken from the notes; `git` history was not re-read for this document).

## ADDENDUM - O1 and O2 are closed (supersedes section 8)

Four further lookups ran after section 8 was written. They eliminate every route that required the model to emit the envelope, and they locate the observed rendering exactly.

### The observed card is a `tool_call` row, not a final card

`web_ui/frontend/src/components/chat/MessageBubble.jsx:189-252` (`RespondToolCallContent`):

- `:194-200` parses the row's `content` as the envelope;
- `:201` `parseToolArguments(envelope ? envelope.arguments : undefined)`;
- `:203-206` - `if (!argsResult.ok) return <pre className="tool-call-raw">{content}</pre>` - when the arguments cannot be decoded the component prints **the entire envelope string, raw, as the card body**.

The envelope is `json.dumps` output with `ensure_ascii` on (`message_display.py:19-26`), so the printed text carries the literal `\u2014` escape and Python's `, ` / `: ` separators. That is the observed screenshot, byte for byte. `{content}` reaches no other surface: `:217` renders `args.content`, `:235` renders `args.report_body`, `:247` renders `JSON.stringify(args, null, 2)` inside a `<details>` with no `open`. The `<pre>` at `:205` is the only place that can show an envelope as prose.

### Why the arguments fail to decode - the provenance chain

1. `bridge.py:2852-2856` (twin `session_manager.py:735-736`): `args_str = func.get("arguments", "{}")`, then `json.loads`, then on failure `args_obj = args_str` - the raw string is kept as `arguments`.
2. `bridge.py:2857-2863` and `:2877-2883` build the row with `tool_call_display_content(tool_name, args_obj)` = `json.dumps({"name": ..., "arguments": args_obj})`. With a string `args_obj` the arguments are **double encoded**, so an em dash is escaped twice and survives as `\u2014`.
3. The legacy branch at `bridge.py:2874` / `session_manager.py:753` does `json.loads(args_str.replace("'", '"'))`: the repo already knows arguments sometimes arrive as a **Python repr with single quotes**. The structured branch at `:2853` does a plain `json.loads` and fails where the legacy branch succeeds. That asymmetry is the seed of the failure.
4. Frontend `parseToolArguments` (`MessageBubble.jsx:147-161`) attempts up to `MAX_ARGUMENT_DECODE_DEPTH` string decodes; a single-quoted Python repr is not JSON, so it returns `{ok:false}` and `:205` takes over.

Consequence for the operator's complaint: the answer prose lives in `arguments.content`. When the arguments do not decode, that field is unreachable and the operator sees wall-of-JSON **instead of the answer**. The Respond call is not invisible - it is visible only as undecoded raw text, which is why it does not read as a tool call either.

### Routes now ruled out (do not spend time on them)

- **Model emitted the envelope as text.** No synthesis path exists: `synthes|no text|empty content|tool_calls[0]` over `web_ui/backend agent` returns only unrelated hits (`workspace_routes.py:870`, `image_ingest.py:63`, `auth_boundary.py:52`). Nothing strips an envelope-shaped assistant `content` on the outbound path either, so such a string would have to be created somewhere, and nowhere does.
- **A `tool_call` row carrying `is_final=True`.** Hardcoded `False` at `bridge.py:2861`/`:2881` and `session_manager.py:742`/`:762`; the frontend refuses to graft it on (`useStore.js:143`, `adaptWorkerEvent.js:117-125`); and `finalCardText` excludes `msg.content` for that role, so it could not be labelled Final in any case. **The `foldToolPair` `is_final` copy is therefore NOT the seam, which supersedes D2c.**
- **An envelope-shaped `tool_result`.** `tools/respond.py:57-118` returns `self.content`, the answer prose (plus a report-write note on the error path at `:116`); `agent/core/tool_executor.py:543` stores exactly that as the `role: 'tool'` content. Never an envelope.

### The two defects that remain

- **Backend, the cause.** Unparseable arguments are laundered into `arguments` as a string instead of being repaired or refused (`bridge.py:2853`, `session_manager.py:735`). Fix: one decode helper shared by both branches - the single-quote repair already present at `:2874` plus the repo's JSON-repair guard - and if it still fails, store an explicit error shape rather than a bare string.
- **Frontend, the amplifier.** `:203-206` treats "cannot decode" as "show the wire payload as the card body". Fix: keep raw JSON inside the collapsed `<details>` at `:242` and give the card an explicit failure line, so a malformed call never occupies the answer slot.

Order matters: fixing the decode makes the answer reappear; fixing `:205` makes the next malformed call degrade honestly instead of impersonating a final answer.
