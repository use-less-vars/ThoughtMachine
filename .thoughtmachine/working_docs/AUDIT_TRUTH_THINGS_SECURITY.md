# AUDIT — "the truth of things" + security posture

**What this is.** A composed audit of five read-only investigations (display truth, buttons, workers
as things, security posture, machine-state unifier) against `dev` at `17d6ac57`, plus six
orchestrator-verified verdicts that take precedence over any reader's phrasing.

**Tree.** `dev @ 266bdb38` — the commit this document lives in. It was **composed** at `17d6ac57`
(dev HEAD at read time); PR #608 (`feat/w5-payload-dump`) merged at `d7c88b80` in between, eight
minutes before this document was committed, so the document's own "does not exist" measurement of
`thoughtmachine/payload_dump.py` is **superseded by that merge, not falsified by it**. The **running
backend process reports `0b041e95`** (`CheckSystem` version) — one **docs-only** commit behind HEAD.
Every source claim below was read from the tree; the running process is therefore equivalent for code
claims and is *not* evidence for behaviour.

**What was NOT measured — read this before quoting anything:**

| Not measured | Why |
|---|---|
| No live UI was clicked | no browser session in this audit |
| No exec / no test run | the exec container is **STOPPED** (`ContainerStatusTool`) |
| **The live pause test did not run** | same stopped container — pause is verified by source-read only, not by observation |
| Payload mirror / dump replay | `thoughtmachine/payload_dump.py` was **measured absent at `17d6ac57`**; PR #608 merged it at `d7c88b80` eight minutes later, so it **exists on `dev` at `266bdb38`**. The UI-vs-payload comparison is **UNRUN**: it needs `provider_config['dump_payload']` set true (RESTART_REQUIRED, defaults false) **plus a server restart**, which this read-only audit window could not do |
| Resume's guard behaviour, dead-state vocabulary, three result envelopes | reader budget (Q2 §3–§5) |
| Dedup of the doubled status line | reader budget (Q1 §5) |
| Docker-socket talkers, build/install tools, MCP grain, git-tool host path end-to-end | reader budget (Q4 §1) |
| Key-in-log / key-in-result paths, vault store write-only property, PR #604 | reader budget (Q4 §3) |
| Survivors enumeration after a kill | reader budget (Q4 §4) |
| Whether a `state` frame already exists on the runtime protocol | reader budget (Q5) |

Where a source file marked something NOT MEASURED, it stays NOT MEASURED here. No claim in this
document is stronger than its instrument.

---

## Executive verdict

| Q | Question | Verdict | Most load-bearing root |
|---|---|---|---|
| Q1 | Is the UI showing the truth? | **PARTIAL** | `DISK:web_ui/frontend/src/components/MessageBubble.jsx:627` — red is keyed on `metadata.system_notice === true`, a backend-authored *metadata flag*, not on role and not on a provenance field; the frontend composes its own visible sentences (`DISK:web_ui/frontend/src/components/chat/adaptWorkerEvent.js:16-21`) |
| Q2 | Do Pause / Stop / Resume work, and are they scoped? | **PARTIAL** (source-read only; live test did not run) | `DISK:web_ui/backend/workspace_routes.py:1618` — the Stop route calls `_stop_worker_instance(ws_dir, name, instance_id)` **with the session omitted**, making the registry guard at `:1448` vacuous; Kill at `:1661` inherits it [ORCH-VERIFIED] |
| Q3 | Are workers configurable *things*? | **FALSE** | `DISK:agent/models/worker_definition.py:16-103` — `WorkerDefinition` has **no `token_limit`, no `provider`, no `model` field**, so the knobs do not exist to be edited; the instance's config is built once at `DISK:tools/workspace/worker_thread.py:6292-6293` |
| Q4 | Security posture (4 ranked threats) | **PARTIAL — two sub-threats OPEN** | OPEN: `DISK:tools/mcp_client.py` `start()` → direct `subprocess.Popen`, bypassing `host_port` [ORCH-VERIFIED]; OPEN: the unscoped Stop/Kill above. CLOSED/PARTIAL: `host_bash` is gated (`DISK:tools/host_bash_tool.py:89`); kill is a real verb but targeting is unsound |
| Q5 | What blocks `machine_state(scope)`? | **FALSE** (it does not exist) | `DISK:agent/core/state.py:181-188` — `ExecutionState` is a five-value lifecycle enum with **no tool field**; no `current_tool` anywhere; and no scope key (`worker:`/`session:`/`job:`) exists in the tree |
> Root discipline: the Stop call line was first reported as `:1620` (the kill banner) and corrected to `:1618` by re-reading; the two-instrument check caught it. Treat every line number here as re-readable, not as testimony.

---

## Q1 — Display truth

### 1.1 Provenance distinctness — verdict: NO `provenance` FIELD [READER-MEASURED]

Zero matches for the token `provenance` in `DISK:agent/core/message.py`, `DISK:agent/core/state.py`,
`DISK:web_ui/backend/bridge.py`.

`Message` is a bare `dict` subclass (`DISK:agent/core/message.py:44`) — no schema, so there is no
field whose declared job is "who authored this text: core vs UI". What stands in for one field is a
set of ad-hoc keys with different owners:

- `is_system_notification: bool` — set explicitly at injection sites; doctrine at
  `DISK:agent/core/message.py:5-7`: "No content-based derivation".
- `metadata.system_notice: True` — the red marker, set only by `make_system_notice()`
  (`DISK:agent/core/message.py:61-79`).
- `metadata.kind` — what happened (`'pause_nudge'`, `'stop_notice'`, …), same helper.
- `metadata.warning_id` — per-notice uuid, same helper.
- `client_only: True` — frontend-only key, never produced by core.

Consequence: core-authored text is distinguishable from *some* UI text, but by **4–5 independent
keys**, not by one. Any consumer asking "is this the truth, as said by the core?" must know all of
them.

### 1.2 Where red comes from — verdict: red keys on a metadata flag, not role [READER-MEASURED]

CSS: `DISK:web_ui/frontend/src/styles.css:665-682` `.message-system-notice` (`border-left: 3px solid
var(--danger)`, `color: var(--danger)`), with the comment naming the condition
`metadata.system_notice === true`. A second, muted red tier exists at
`DISK:web_ui/frontend/src/styles.css:650-663` (`.message-system-as-user`,
`rgba(255,100,100,.1)` + `color:#c99`) — two red-ish tiers, only one "urgent".

Class construction, all in `MessageBubble`:

- `ROLE_STYLE` role→{className,label} (`DISK:web_ui/frontend/src/components/MessageBubble.jsx:51-62`);
  `system → {className:'message-system-as-user', label:'System'}`.
- `effectiveRole` falls back to `'system'` on `msg.is_system_notification`
  (`DISK:.../MessageBubble.jsx:620-624`).
- `isSystemNotice = !!(msg.metadata && msg.metadata.system_notice === true)`
  (`DISK:.../MessageBubble.jsx:627`); selection at `:628-630`.
- `isEphemeral = msg.client_only === true` (`DISK:.../MessageBubble.jsx:635`); applied at `:640`.
  `.message-ephemeral` is `DISK:web_ui/frontend/src/styles.css:684-696`.

So red is honest **iff** every red row really was flagged by the core. Nothing structural enforces
that, because any row can carry `metadata`. `.message-ephemeral` is keyed on a flag the *frontend
itself* sets — the frontend can mark its own text as "not the conversation" but cannot be forced to.

Additional measured hazard: style is partly derived from **content** —
`if (msg.is_system_notification) { if (content.toLowerCase().includes('token') ||
content.includes('⚠️')) return <SystemNoticeText … /> }` (`DISK:.../MessageBubble.jsx:597-601`).
Content-based derivation inside the renderer, directly against the doctrine at
`DISK:agent/core/message.py:5-7`.

### 1.3 The lie check — frontend-authored visible text [READER-MEASURED]

Frontend author-side constants: `'■ Worker completed'`, `'⏹ Worker stopped'`, `'⏸ Worker paused'`,
`'▶ Worker resumed'`, `'Unknown event: '` (`DISK:web_ui/frontend/src/components/chat/adaptWorkerEvent.js:16-21`).

| UI element | What FRONTEND writes | What CORE writes | Verdict |
|---|---|---|---|
| token warning | `notificationContent(resp.message \|\| resp.warning_message, '(Tokens: ${resp.token_count})')` (`DISK:.../adaptWorkerEvent.js:176-186`, join `:142-150`) | `'[SYSTEM NOTIFICATION] ' + warning_message` (`DISK:agent/core/agent.py:1396`) | **DIVERGENT TEXT** — the operator's row carries `(Tokens: N)`; the model's row has no count, and the prefix is stripped for display (`DISK:.../MessageBubble.jsx:390-405`). Same event, two sentences |
| turn warning | `(Turns: ${resp.turn_count})` (`DISK:.../adaptWorkerEvent.js:190-201`) | same core path | same divergence |
| time warning | `(Elapsed: ${resp.elapsed_seconds}s)` (`DISK:.../adaptWorkerEvent.js:208-219`) | same core path | same divergence, plus the `s` unit is frontend-invented |
| `⏸ Worker paused` pill | `pauseNoticeContent`: `resp.notice` if present, else `WORKER_PAUSED_TEXT` (`DISK:.../adaptWorkerEvent.js:167-171`, constant `:19`) | `PAUSE_NOTICE_TEXT`, single-sourced (`DISK:agent/core/message.py:37-43`) | **HONEST PATH IF** `notice` is present; the `\|\| WORKER_PAUSED_TEXT` fallback silently substitutes a frontend sentence on older/partial events |
| completed / stopped / resumed bubbles | literal constants `:16-21` | core event payloads (not compared here) | frontend-authored labels; no equal core sentence verified → UI speech |

Fabrication test: "is the visible string byte-derivable from core-authored text?" For token/turn/time
rows — **no**. The number comes from the payload, so this is embellishment rather than invention,
but the transcript displays a sentence the core never uttered, and prefix-stripping means the
operator cannot tell it is a system notification by text alone.

### 1.4 Payload mirror — verdict: UNRUN (the merge landed after measurement) [ORCH-VERIFIED]

`thoughtmachine/payload_dump.py` **does not exist** on dev `17d6ac57`; the string `dump_payload`
appears nowhere in `agent/`, `thoughtmachine/`, `web_ui/backend/` [ORCH-VERIFIED]. Reader had
independently measured the same absence and additionally found repo-wide `*payload*` glob returning
only `DISK:tests/test_open_sessions_ws_payload.py` and
`DISK:tests/test_resource_container_exec_timeout_payload.py`.

That absence is **real but dated**: branch `feat/w5-payload-dump` (`6f276043`, PR #608) **merged at
`d7c88b80`** — eight minutes before this document was committed — so the dump module **now exists on
`dev` at `266bdb38`**. The sub-check is therefore no longer *blocked on a merge*; it is **UNRUN**.
Running it requires `provider_config['dump_payload']` set true **plus a server restart** (the flag is
RESTART_REQUIRED and defaults false), which this audit's read-only window could not perform.
**Measured absent at `17d6ac57`; merged eight minutes later at `d7c88b80`; the check remains unrun.**

### 1.5 Duplication — partial, NOT MEASURED [READER-MEASURED]

Measured: the only key-based merging is `mergeToolMessages` keyed on `tool_call_id`, preserving
`_seq`/`_id` from the first insert (`DISK:web_ui/frontend/src/components/chat/adaptWorkerEvent.js:104-150`);
each adapted event gets `_id: eventId(evt)` (`:183` and siblings).

Established: a WS-delivered row and a persisted row **cannot** merge through `mergeToolMessages` (it
requires a non-empty `tool_call_id`, which status rows do not carry), and no content/type key exists
in this adapter.

**NOT MEASURED**: `web_ui/backend/state.py` `source` stamp, `SessionTab.jsx` status_message append
path, `App.jsx` evtKey, `WorkerOutputPanel.jsx` makeDedupKey. Whether the doubled status line
dedupes is **undetermined** — do not infer it.

---

## Q2 — Pause / Stop / Resume

### 2.1 F4 — Stop AND Kill are unscoped [ORCH-VERIFIED]

`DISK:web_ui/backend/workspace_routes.py:1349-1355` defines
`_stop_worker_instance(ws_dir, name, instance_id=None, session_id=None, terminate=False)` — it **has**
a session parameter. The stop route calls it **with the session omitted**
(`DISK:web_ui/backend/workspace_routes.py:1618` `return _stop_worker_instance(ws_dir, name, instance_id)`),
and so does kill (`:1661` region: `_stop_worker_instance(ws_dir, name, instance_id, terminate=True)`).

Inside, `resolved_session_id` is computed from the found directory and used for the command **file**
fence (`DISK:web_ui/backend/workspace_routes.py:1400-1426`), but the in-memory registry fast-path
narrows on the **raw** `session_id` parameter (`:1448`
`if session_id is not None and (key[0] if len(key) > 0 else None) != session_id: continue`), which is
`None`.

Consequence: pressing **Stop** (detach) — and worse, **Kill** (terminate) — in workspace A calls
`thread.stop()`/`thread.kill()` on **every same-named in-process worker in every session, i.e. every
workspace**. The command file is correctly scoped; the fast path is not. Contrast the fixed pause at
`DISK:web_ui/backend/workspace_routes.py:2001-2005`, which passes `resolved_session_id`.
**One-argument fix.**

Reader's Q2 reached the same conclusion independently by a slightly different route (it quoted the
guard at `:1452-1454` and the match/kill loop at `:1463-1469`); the verdict above is authoritative on
line numbers, the finding is agreed.

### 2.2 F4 is structural [ORCH-VERIFIED]

`DISK:tools/workspace/worker_registry.py:196-198` keys `(session_id, worker_name, instance_id)` —
**no workspace dimension**. Isolation depends entirely on every caller filtering on `session_id`.
Pause does; Stop and Kill do not. [READER-MEASURED corroboration: the Q2 reader states the same and
adds that the disk layout `<workspace>/workers/<session_id>/<label>` *is* per-workspace, so only live
identity lacks the dimension.]

### 2.3 Pause — mapped and scoped [READER-MEASURED]

| Hop | Passed | Root |
|---|---|---|
| `POST /{ws_id}/workers/{name}/pause?instance_id=` | `ws_id`, `name`, `instance_id` | `DISK:web_ui/backend/workspace_routes.py:1869` |
| directory resolve | `ws_dir`; `resolved_session_id`; `resolved_instance_id` | `:1935-1972` |
| `signal_pause(...)` | `resolved_session_id`, `name=name`, `instance_id=resolved_instance_id`, `manual_only=True`, `registry=_worker_registry`, `lock=_registry_lock` | `:2001-2005` |
| `signal_pause` body | matches `key[0]==session_id` (when not None), `key[1]==name`, `key[2]==instance_id`; snapshot under lock, signal outside it | `DISK:tools/workspace/pause_delivery.py:142-196` |
| `thread.pause(manual_only=True)` | `False` ⇒ REFUSED receipt; exception ⇒ REFUSED with reason | `DISK:tools/workspace/pause_delivery.py:186-197` |

The historic `signal_pause(None, …)` bug is **fixed on this path** — the route passes the resolved
session *and* instance, and the code carries a comment stating why `None` would be wrong
(`DISK:web_ui/backend/workspace_routes.py:1997-2000`).

Two residual weaknesses: (a) the resolution loop `break`s on the FIRST session directory containing
that name (`:1940-1954`) — with two sessions in one workspace holding the same worker name, the route
pauses whichever `iterdir()` yields first; (b) a **legacy** (sessionless) worker keeps
`resolved_session_id = None` even on the pause path (`:1946-1954`), so pausing it is also
session-wide — bounded by the legacy layout existing.

Receipt vocabulary is exhaustive and honest: `acknowledged | queued | refused | no-live-instance`
(`DISK:tools/workspace/pause_delivery.py:62-67`), with `pause_status_text()` mapping one fate to one
sentence (`:236-265`).

### 2.4 Stop / Kill / Reset [READER-MEASURED]

| Button | Route | Scoped by session? | Root |
|---|---|---|---|
| Stop | `_stop_worker_instance(ws_dir, name, instance_id)` → file `command.json` (scoped) + in-process `thread.stop()` (**unscoped**) | **NO in-process** | `DISK:web_ui/backend/workspace_routes.py:1618`, `:1447-1469` |
| Stop all | `_enumerate_worker_instances(ws_dir, session_id=body.session_id)` then per-worker `_stop_worker_instance(..., session_id=target_session_id)` | **yes** — it passes the session it just enumerated; the shared helper's guard is correct, the single-worker route just does not use it | `:1521-1567`, `:1478-1520` |
| Kill | same helper, `terminate=True` → `thread.kill()` | **NO in-process** | `:1661`, `:1463-1469` |
| Reset | **no reset route exists** in `workspace_routes.py` (all `reset` matches are the word "preset": `:1278`, `:2301`, `:2531-2545`) | **NOT MEASURED** — the `self.session_id`/`_find_all_worker_threads` path was not located in `bridge.py` | — |

So STOP does not have the same scoping as PAUSE. That asymmetry is the bug, not a missing feature.
Note also that **Stop-all is correct** — which is the cheapest evidence that the helper was always
able to be right.

### 2.5 Resume — route mapped, guards NOT MEASURED [READER-MEASURED]

`POST /{ws_id}/workers/{name}/resume` (`DISK:web_ui/backend/workspace_routes.py:2103`) resolves the
directory like pause (same `resolved_session_id`/`resolved_instance_id`, `:2145-2175`) and returns
`resumed` only when an in-memory thread was genuinely revived, `queued` when the command went to the
fenced channel, `refused` when a stop is already in flight (docstring `:2120-2142`).

**NOT MEASURED**: the body after `:2175` (the actual `thread.resume()` call, and whether it filters
the registry by session). Given the Stop leak, resume likely copies the same pattern — **unverified,
do not quote**. Also NOT MEASURED: whether resume refuses a **killed** worker (never revived per
`:1634-1657` docstring) versus a **detached** one (`:1358-1362`).

### 2.6 Dead states and result envelopes — NOT MEASURED

Measured only the HTTP receipt vocabulary: pause `acknowledged|queued|refused|no-live-instance`;
stop `ok`; resume `resumed|queued|refused`; all `404 not_found`. `DISK:agent/core/state.py`
`ExecutionState` and the frontend status vocabulary were **not read in the Q2 pass** (they were read
in the Q5 pass — see Q5 §5.2: a five-value lifecycle enum, no tool field), so the requested UI-vs-backend
state diff, including whether a `QUEUED` state exists, is unreachable, or is never emitted, is
**undetermined**. Do not infer it.

The three *result* contracts (in-tool sleep vs container exec vs dispatch wait) were not located.
Relevant measured context only: `PAUSE_NOTICE_TEXT` (`DISK:agent/core/message.py:37-43`) is documented
as the one body both the main agent's `pause_nudge` and the worker's `worker_paused.notice` must carry.

---

## Q3 — Workers as things

### 3.0 The shape [READER-MEASURED]

A worker has a **definition** (a `WorkerDefinition` row in `<workspace>/workers.json`, editable at
runtime) and an **instance** (a `WorkerThread` object). The instance copies the parent agent's config
at build time and applies ~6 definition overrides; the copy is built **ONCE** and never rebuilt, so
definition edits do not reach a live instance. Provider, model and `token_limit` are **not fields of
the definition at all** — they are parent-inherited, i.e. global.

### 3.1 Token limit per instance [READER-MEASURED]

| Fact | Root |
|---|---|
| The definition schema has **no `token_limit` field** | `DISK:agent/models/worker_definition.py:16-103` (fields: name, description, system_prompt, tools, permission_footprint, timeout_seconds, max_retries, max_turns, temperature, max_tokens, truncation_limit, warning_threshold_tokens, critical_threshold_tokens) |
| The instance inherits the budget from the parent agent config dict | `worker_cfg = dict(cfg)` where `cfg = self._agent_config_dict` — `DISK:tools/workspace/worker_thread.py:5055-5057` |
| The reported budget is read from that inherited dict | `value = (self._agent_config_dict or {}).get("token_limit")` — `DISK:tools/workspace/worker_thread.py:3184`; property docstring at `:3172-3183`: "the `token_limit` the worker inherited from the parent config (a worker never resolves a model window of its own)" |
| `_build_agent_config` overrides only system_prompt, temperature, enabled_tools + resolved_tool_names, max_turns, token_monitor_warning_threshold, token_monitor_critical_threshold, timeout_seconds, time_warning_threshold, time_monitor_enabled, stop_check, permissions | `DISK:tools/workspace/worker_thread.py:5063-5160` |
| It never overrides `token_limit` | same block — no `definition.get("token_limit")` occurs in the file's config builder |
| The config is built lazily, once, then cached | `if self._agent is None: agent_cfg = self._build_agent_config()` — `DISK:tools/workspace/worker_thread.py:6292-6293`; also `:9507` in the run path |

- **(a) Can an agent change a LIVE worker's token limit without a restart? NO.** `token_limit` is
  `HOT_SWAPPABLE` at the *AgentConfig* level (`DISK:agent/config/models.py:106`) — that is the
  main-agent hot-swap path; a worker is not on it. The budget is frozen into a Pydantic `AgentConfig`
  held by `self._agent` (`:6293`). Only respawn or restart changes it.
- **(b) Can the user do it from any UI route? NO — and not because of a permission, because the field
  does not exist.** The blueprint edit route is real: `PATCH /{ws_id}/workers/blueprints/{name}` →
  merge → `WorkerDefinition.model_validate` → atomic rewrite of `workers.json`
  (`DISK:web_ui/backend/workspace_routes.py:1013-1072`; create `:1076-1110`). But `token_limit` is not
  in `WorkerDefinition`, so a PATCH carrying it is silently dropped by validation, not stored.
- **(c) Read once at spawn, not per turn.** Build site `:6293`; the *display* value is re-read from
  the injected dict per call (`:3184`), but that dict is the spawn-time parent snapshot.
- **Documentation contradiction:** `warning_threshold_tokens`/`critical_threshold_tokens` say they are
  "DERIVED from the worker's `token_limit` budget (60%/80%)" (`DISK:agent/models/worker_definition.py:85-103`)
  — but the definition cannot declare a `token_limit`. Only the derived thresholds are settable; the
  quantity they derive from is not. **A control that cannot do its job.**

### 3.2 Provider per worker — NO [READER-MEASURED]

- Provider and model come from the **parent** config: `provider_type = cfg.get("provider", "")`,
  `model = cfg.get("model", "")` (`DISK:tools/workspace/worker_thread.py:5049-5051`); build fails
  closed if either is missing (`:5052-5056`).
- Forwarded unchanged, only renamed (`worker_cfg["provider_type"] = worker_cfg.pop("provider")`,
  `:5058-5061`).
- `WorkerDefinition` has **no `provider`, no `model`, no `provider_id`** field
  (`DISK:agent/models/worker_definition.py:16-103`). Zero `provider_id`/`LLMClient` construction hits
  in `tools/workspace/` except a comment at `DISK:tools/workspace/worker_thread.py:2077-2078`.
- Verdict: provider/model are **global-only**. Per-definition and per-instance providers are not
  modelled. **NOT MEASURED**: the actual `LLMClient`/provider-factory construction site — the reader
  traced the config key that carries it (`provider` → `provider_type`, `model`), not the constructor.

### 3.3 The settings map [READER-MEASURED]

| Setting | Where it lives | Editable at runtime? | What breaks if changed |
|---|---|---|---|
| token limit (context budget) | **not modelled on worker**; inherited from parent cfg (`DISK:tools/workspace/worker_thread.py:5055`, read `:3184`) | No — not even expressible | Nothing, because nothing reads a worker-level value; changing the parent's affects only *new* workers |
| warning / critical token thresholds | definition → overrides into cfg only when non-None (`:5133-5141`) | Yes — PATCH blueprint writes `workers.json` | Live instance unaffected (cfg already built); next spawn picks it up |
| model | **global-only** (`cfg["model"]`, `:5050`) | No (not in definition) | n/a |
| provider | **global-only** (`cfg["provider"]` → `provider_type`, `:5049,5058`) | No (not in definition) | Spawn fails closed if empty (`:5052`) |
| tools enabled | definition `tools` + capability registry clamp | Yes (PATCH), but only narrows: registry blocklist + parent clamp (`_worker_granted_tool_names`, `:5093-5100`), and `AgentConfig` intersects `resolved_tool_names` at run time (`:5096-5102`) | Cannot widen beyond parent — by design, defence in depth |
| system prompt | definition (required field) | Yes (PATCH) | Live instance keeps its built prompt |
| temperature | definition, else `WORKER_DEFAULT_TEMPERATURE` (`:5083-5087`); parent's never inherited (`:5077-5078`) | Yes (PATCH) | Live instance unaffected |
| max turns | definition, else parent `max_turns`, else 100 (`:5125-5132`) | Yes (PATCH) | Live instance unaffected |
| timeout / retries | definition `timeout_seconds`, `max_retries`; instance also applies `time_warning_threshold = 0.8×timeout` (`:5142-5152`) | Yes (PATCH) | Live instance unaffected |
| permissions | definition `permission_footprint` **restrictively merged with the session** at build (`_restrictive_merge`, `:5155-5157`) | Definition editable, session is the ceiling | Session narrowing always wins |

Instance-level (in no definition): `instance_id`, `instance_label`
(`DISK:tools/workspace/worker_thread.py:3166-3169`), lifecycle status, `current_context_tokens`
(`:3191`), budgets `_max_runtime_s`/`_max_token_usage` (`:3211-3216`).

### 3.4 The gaps for "workers as things" [READER-MEASURED]

1. **No per-instance editable record.** The editable unit is a *name* in `workers.json`
   (`WorkerDefinition.name`), not an instance. Two live instances (`architect`, `architect#2`) share
   one definition; there is no per-instance override layer anywhere. **The UI can edit a class; it
   cannot edit an object.**
2. **No token-limit field to edit** (`DISK:agent/models/worker_definition.py:16-103`;
   `DISK:tools/workspace/worker_thread.py:3184`).
3. **Edits do not reach live instances.** `self._agent` is built once
   (`DISK:tools/workspace/worker_thread.py:6292-6293`); `self.definition` is a spawn-time snapshot;
   nothing watches `workers.json`. There is no reload/reconfigure verb — only spawn/kill.
4. **No provider/model independence** (§3.2).
5. **Identity has no workspace dimension and no durable instance record.** Registry key
   `(session_id, worker_name, instance_id)` (`DISK:tools/workspace/worker_registry.py:196-198`); disk
   layout `<workspace>/workers/<session_id>/<label>` (`WorkerRegistry.worker_dir`,
   `DISK:tools/workspace/worker_registry.py:~247-274`). Definition persistence *is* per-workspace;
   live identity is keyed by session only, and an instance's identity dies with the process.
6. **UI surface is blueprint-only.** Routes: `GET /workers` (`DISK:web_ui/backend/workspace_routes.py:648`),
   `GET /workers/active` (`:885`), `GET /workers/blueprints` (`:993`), `GET /workers/blueprints/{name}`
   (`:1000`), `PATCH /workers/blueprints/{name}` (`:1013`), `POST /workers` (`:1076`), plus lifecycle
   `/stop`, `/kill`, `/resume`, `/pause`. **No GET/PATCH route for a live instance's settings**; the
   closest is `GET /workers/active`, which reports state, not settings.

---

## Q4 — Security posture

Four ranked threats, one verdict each. Roots copied verbatim from the Q4 evidence file and the
orchestrator verdicts.

| # | Threat | Verdict | Best root |
|---|---|---|---|
| 1 | Visible permissions must not lie | **PARTIAL** | Enforcement is invocation-time (`DISK:agent/core/tool_executor.py:815-838`), but the static guard that would stop a tool re-entering the surface is **parked** (`DISK:.thoughtmachine/working_docs/tool_no_wrapping_guard.py:1-84`) |
| 2 | No host execution outside a named gate | **OPEN** | `DISK:tools/mcp_client.py` `start()` → direct `subprocess.Popen` [ORCH-VERIFIED] |
| 3 | Kill switch absolute | **PARTIAL** | `DISK:tools/workspace/worker_thread.py:3622` `kill()` is a real terminating verb that reaches a blocked tool call; no survivors enumeration (NOT MEASURED) |
| 4 | No cross-workspace authority | **OPEN** | `DISK:web_ui/backend/workspace_routes.py:1618` + `:1661` (session omitted) over a key with no workspace dimension (`DISK:tools/workspace/worker_registry.py:196-198`) |

### 4.1 Chokepoints [READER-MEASURED + ORCH-VERIFIED]

| Surface | Class / entry | Grain | Arbitrary host command? | Which layer refuses |
|---|---|---|---|---|
| Host port | `DISK:thoughtmachine/host_port.py` — `host_run`, declared the single port at `:1-9` | per-caller grain; mapping table `:73-96` (git accepts **write tier only**, `:91-96`) | Yes, by design — the port *is* the door | Fixed order at `:6-9`: identity → workspace operator kill switch → effective grant → credential-shaped env → cwd containment → argv typing |
| `host_bash` | `DISK:tools/host_bash_tool.py:65` `class HostBashTool(ToolBase)`, `:70` `name = "host_bash"` | `host_bash` | Yes (that is its purpose) | **Two layers**: `required_categories = ["host_bash:allow"]` at `DISK:tools/host_bash_tool.py:89`, plus in-tool `allow_host_resources` via `DISK:tools/host_resource_policy.py:1-13` before the grain/approval flow; default grain `banned` (`:13-16`); every call audited with a redacted command (`:24-28`). Executes through `host_run` (`:54`) |
| MCP stdio child | `DISK:tools/mcp_client.py` `start()` | `mcp` grain (not exercised — NOT MEASURED) | **Yes — un-ported** | **None today** (see 4.2) |
| Host git (worktree bootstrap) | `DISK:tools/workspace/worktree_defaults.py` → grain `git` | `git` write tier only | No (fixed argv) | `host_port` step 1 refuses unknown grains; `read` refused deliberately (`DISK:thoughtmachine/host_port.py:91-96`) |
| Git tools | `GitReadTool` / `GitWriteTool` | `git` (+ `allow_host_resources` ceiling) | Not measured end-to-end | `DISK:tools/git_info_tool.py:525-531`: the host-execution helper is fail-CLOSED on any import/read error, citing `host_resource_policy.workspace_allows_host_resources` and a `host_bash` override that "bans on any reader error". `GitWriteTool` fails closed on an absent workspace id (`DISK:tools/git_write_tool.py:731-735`, value taken from a ticket's residual table, **not re-read at this rev**) |
| Compliance example | `DISK:tools/kb_schema.py:594-614` | n/a | No | Routes through `host_run`, local import to keep stdlib-only load |
| Docker-socket talkers, build/install tools | — | — | — | **NOT MEASURED** |

**`host_bash` is gated, not unregistered** [ORCH-VERIFIED]. Registered at
`DISK:tools/__init__.py:261-262` (inside `try/except ImportError`, failure recorded via
`_record_import_failure` at `:264`); its own comment at `DISK:tools/host_bash_tool.py:79-88` explains
that a bare `["host_bash"]` would gate **nothing** because `check_required_categories` skips entries
without `':'` (`DISK:security/security_gate.py:1483-1485`). **Record this as a control that does its
job, and note the trap it avoids** — the value part is mandatory, and `host_bash` is absent from the
shared rank tables (`GRANT_LEVEL_RANKS`, `WORKSPACE_CEILING_LEVELS_RANKS`), so the required value must
be the literal `"allow"`.

**Is `host_port` + `git_*` the complete set? No.** See 4.2.

### 4.2 The second host-execution path — OPEN, knowingly [ORCH-VERIFIED]

`DISK:tools/mcp_client.py` `start()` calls `subprocess.Popen(...)` directly, with the comment
`DEFERRED HOST EXECUTION — DO NOT MIGRATE YET`, stating that it bypasses
`DISK:thoughtmachine/host_port.py`, deferred because `host_run_async` is a signature-only stub that
raises `NotImplementedError`. It is pinned by `DISK:tests/test_mcp_client_uses_host_port.py`.

Therefore **any claim that `host_port` is "the ONLY module permitted to import subprocess" is false on
this tree** — including `host_port.py`'s own docstring claim at `:1-9`. A pinning test records the
deferral; a pinning test is not a fix. The reader measured the same block independently, quoted at
`:222-234`, and added that the async entry point it needs does not exist as real code.

### 4.3 Confused deputy [READER-MEASURED]

**The guard is parked.** `DISK:.thoughtmachine/working_docs/tool_no_wrapping_guard.py:1-84`: not
collected by CI (outside `tests/`, filename is not `test_*.py`); 13 open violations today (5 letter-a
IMPORT, 7 letter-b REGISTRY, 1 letter-c DYNAMIC) ⇒ 3 of its 4 tests would fail on a clean checkout. It
parses pure `ast` and asserts: (a) no tool module under `tools/` imports another tool module/class;
(b) `TOOL_CLASSES`/`SIMPLIFIED_TOOL_CLASSES` referenced only from `tools/__init__.py`; (c) no
`importlib.import_module`/`__import__` inside `tools/`. Its header records a detection defect:
`class GitWriteTool(GitReadTool)` is neither a tool module nor a direct `ToolBase` subclass, so
`ToolBase`-keyed scoping "silently exempts the second-worst site".

**What it cannot catch.** All three letters are syntactic; a tool that calls another tool's
`execute()` is invisible to it — precisely the shape of the retired `PaginateTool`.

**Permission is enforced at INVOCATION.** `DISK:agent/core/tool_executor.py:815-820`
`get_effective_permissions(..., session_id=, workspace_id=)` then `:833-838`
`check_required_categories(required_categories, effective, tool_name=…, tool_args=…, description=…)`.
Grants are re-read from disk per call; the id-less fallback merges against `_DISK_FAIL_CLOSED_SESSION`
(`:829-831`) so it "can only ever restrict, never grant". Advertisement cannot substitute for
enforcement — that half is sound.

**`ticket-bug-paginate-tool-bypasses-required-categories.md` — REFUTED at this rev, on existence.**
`tools/paginate_tool.py` does not exist (42 modules in `tools/`, no paginate tool); grepping `tools/`
for `paginate` returns only prose (`DISK:tools/file_search_tool.py:34`, `DISK:tools/glob_tool.py:28`).
Defect 1 has no carrier. Two live residues: (i) the enabling primitive survives —
`DISK:tools/__init__.py:98-103` `get_tool_class(name)` still resolves any registered class by
`__name__`, only the caller is gone; (ii) the ticket's residual claims (re-gate borrowing an
un-computed ceiling; `ci` absent from `_WORKSPACE_RESOURCE_MAP`) are **NOT MEASURED** at this rev.

**Partial progress.** `DISK:tools/__init__.py:70-103` now exposes `register_tool_class` /
`iter_tool_classes` / `simplified_tool_classes` / `get_tool_class`, with the comment that everything
outside `tools/__init__.py` goes through these accessors instead of naming `TOOL_CLASSES` (letter (b)).
The accessor exists; the guard that would enforce its use is still parked.

### 4.4 Credential boundary — PARTIAL [READER-MEASURED]

- Handover is declared and name-logged: only tools with `inherits_parent_api_key` receive the live key
  (`DISK:agent/core/tool_executor.py:948-970`); the `CREDENTIAL_USE` event carries
  `credential_name='parent_api_key'`, never the value.
- `{{credential:<name>}}` placeholders are gated: names collected before injection (`:1021-1028`,
  because `inject()` is irreversible), `credential:use` required, fail-closed when the gate is
  unavailable (`:1030-1069`, "must never hand out a secret" at `:1059-1069`).
- Single consumption point: `DISK:agent/core/llm_client.py:280`
  `ProviderFactory.create_provider(..., api_key=config.api_key, ...)`.
- Config-change redaction: `DISK:agent/core/agent.py:65-73` (`excluded_fields = {'api_key',
  'stop_check'}`), `:205-210` (`_audit_config_change` "redacted"), `:876-890` (equality excludes
  `api_key`).
- `host_bash` audit redacts secret-looking `os.environ` values from the recorded command
  (`DISK:tools/host_bash_tool.py:24-28`).
- **No redaction helper in `security/`** — six files, zero matches for `redact`.

**Strongest measured exposure surface** (surface, not a demonstrated leak): the live key is placed
*inside the tool-argument dict* (`DISK:agent/core/tool_executor.py:954`,
`tool_args['agent_config']['api_key']`) and handed to a tool class. Any arg repr, or any echo of
`agent_config` into a result, log or exception message, surfaces it — no layer stands between that
dict and the transcript. **NOT MEASURED**: whether such an echo path exists in practice; the vault
store's write-only property; PR #604.

### 4.5 Kill switch — PARTIAL [READER-MEASURED]

- **One terminating verb.** `DISK:tools/workspace/worker_thread.py:3622` `kill()`; docstring `:3625`:
  "PHASE 2.1a: this is the ONLY termination path — `stop` detaches".
- **Latch ordering is a stated invariant**: `_stop_event.set()` first, `status = "killed"` second
  (`:3639-3643`) — "a terminal status must never be observable before the latch it implies".
- **A worker blocked inside a tool call IS reachable.** `kill()` calls
  `_terminate_tracked_executions()` ("terminate any in-flight blocking tool call so the run loop can
  observe the stop event and exit"; default-on, and the only unblocker when the flag is off) and sets
  a **per-worker** `_turn_cancel` token — explicitly "not a process-global interrupt: killing this
  worker must never cancel another worker's tool call". Queued queries are refused, not dropped
  (`reject_queued_queries("killed")`).
- **Process mode makes the promise twice, in order.** `DISK:tools/workspace/worker_runtime_process.py:1419-1444`:
  `control kill` while the ack channel is up, then `close()` sends `shutdown` and **asserts** the
  process is gone; a missing ack is tolerated because `close()` makes the promise true; an
  already-lost runtime raises `WorkerRuntimeLost` "only after `close` has made sure nothing is left
  running". `DISK:tools/workspace/worker_runtime.py:1944` mirrors it (worker first, runtime second).
- **Dependents.** Boot reaper in `DISK:tools/workspace/worker_bodies.py:1-14` exists *because* a leaked
  live child (pid 347906) was once "unnameable — no registry instance referenced and no sweep could
  find it". Records are per-workspace (`:73-76`: "a workspace that cannot SEE another's records cannot
  reap them either"); ownership is THIS SERVER INCARNATION, not the machine boot (`:18-22`);
  `REAP_TIMEOUT_S = 2.0`; "a kill we cannot verify is reported as such — never assumed" (`:98-100`).
  Container teardown excludes non-ephemeral classes fail-closed
  (`DISK:tools/workspace/worker_container.py:111-157`).
- **NOT MEASURED**: any survivors list / aggregate guarantee that every dependent (containers +
  bodies + subprocesses) is enumerated and reaped after one kill.

Verdict: the kill *action* is absolute for its target, including a blocked tool call. What is not
established is a survivors enumeration, and the action's absolute-ness is undermined by the targeting
layer above it (§2.1).

---

## Q5 — The `machine_state(scope)` unifier

### 5.1 The four loops, as they exist [READER-MEASURED]

| # | Loop | file:line | Slice constant | Reads today |
|---|---|---|---|---|
| 1 | `WorkerThread.send_query` | `DISK:tools/workspace/worker_thread.py:3330` (slice used `:3416`) | `QUERY_WAIT_SLICE_SECONDS = 0.5` (`:118`) | its own private reply queue — `reply_q.get(timeout=slice_timeout)` (`:3418-3420`); the CALLING thread's bound pause/turn-cancel tokens (docstring `:3333-3336`) |
| 2 | `ProcessWorkerRuntime._await_reply_or_pause` | `DISK:tools/workspace/worker_runtime_process.py:1114` (slice used `:1194-1195`) | `DISPATCH_PAUSE_POLL_SECONDS = 0.1` (`:103`) | a `futures.Future` for the reply — `future.done()` `:1155`, `future.result(timeout=min(remaining, DISPATCH_PAUSE_POLL_SECONDS))` `:1194`; `self._pause_observations[query_id]` `:1162`; `self._pause_requested.is_set()` `:1201` |
| 3 | `WorkerThread._action_join` | `DISK:tools/workspace/worker_thread.py:11037` (slice `:11203`) | literal `0.25` — `time.sleep(0.25)` `:11203`, documented `:11042` (no named constant) | the job registry — `registry.job(job_id, session_id=self.session_id)`; the resolved thread's `status` strings compared inline (`'paused'`/`'detached'`/`'killed'`, `:11046-11049`); the caller's turn-cancel token via `_join_cancel_check` (`:11205`) |
| 4 | `Sleep` | `DISK:tools/sleep_tool.py:70` (slice used `:197`) | `SLICE_SECONDS = 0.1` (`:51`) | `cancel_event.wait(min(SLICE_SECONDS, remaining))` (`:197`); `pause_requested()` / `_active_event` re-exported from `DISK:tools/cancellation.py` (`:55-66`, used `:192-194`); `self._external_stop()` (`:202`) |

All four are **slice-and-recheck loops over a private latch**, each with its own granularity. None
reads anything another loop could also read. That is the whole gap.

### 5.2 Blocker: no in-flight tool registry

`DISK:agent/core/state.py:181-188` `ExecutionState` is a five-value **lifecycle** enum
(`RUNNING/PAUSING/PAUSED/STOPPED/READY`) with no tool field; `AgentState` is the dataclass at `:202`;
`current_tool` appears nowhere in `agent/core/state.py`, `tools/workspace/worker_thread.py` or
`tools/workspace/worker_runtime_process.py`. The only component that knows a tool call is in flight is
the kill-side tracker reached from `kill()` (`DISK:tools/workspace/worker_thread.py:3622`,
`_terminate_tracked_executions()` at `:3668-3675`) — a register used to *terminate*, not a state anyone
can *read*.

### 5.3 Blocker: process boundary

`runtime_dispatch_handle(worker)` (`DISK:tools/workspace/worker_thread.py:2191`) returns the
`WorkerRuntimeHandle` when the worker is stamped process-mode and `None` in thread mode; dispatch then
branches — `handle.dispatch_query(...)` (`:2352-2354`), otherwise the in-process path keyed off
`declared_runtime_mode(worker)` (`:2355-2357`). Loops 1 and 3 are parent-side; loop 2 is parent-side
*about* a child it cannot reach — it observes `self._pause_requested`, a local `Event` fed by the reader
thread from pause frames (`DISK:tools/workspace/worker_runtime_process.py:1201`); loop 4 runs inside the
worker's own interpreter, in the tool call. In process mode, child activity is knowable only through
frames or a durable record written by the child — and no activity record exists (§5.2).

### 5.4 Blocker: latch multiplicity — four independent holders of "pause intent"

1. Child-side `self._pause_requested` `threading.Event` — `DISK:tools/workspace/worker_runtime_process.py:1201`.
2. Thread-bound/process-global `_active_pause_event()` with TLS binding and a per-thread
   `_fallback_event()` — `DISK:tools/cancellation.py:77-85`, `:88`.
3. The parent's per-`query_id` observation dict fed by pause frames —
   `DISK:tools/workspace/worker_runtime_process.py:1162` (`_pause_observations`), consumed at `:1114-1218`.
4. File-based control: `command.json` written with `_fence()`/`control_seq` and `_PARK_SENTINEL` on the
   input queue — `DISK:tools/workspace/worker_thread.py:3617-3620`.

### 5.5 Blocker: scope vocabulary absent — must be invented

The only `worker:` string in the tree is an **event source label**, not a key:
`source=f"worker:{self.worker_name}"` (`DISK:tools/workspace/worker_thread.py:506`, `:6003`, `:6175`,
`:6235`, `:6378`, …) — no instance, no epoch. (`DISK:tools/workspace/check_system.py:1543`
`scoped["scope"] = "global"` is a vault-status scope, unrelated.) No `session:` or `job:` scope key
exists anywhere measured.

### 5.6 Blocker: mode taxonomy absent

`declared_runtime_mode` (`DISK:tools/workspace/worker_thread.py:2186-2188`) classifies **transport**
(thread vs process), not activity. Activity is expressed as ad-hoc status strings compared inline
(`'paused'`, `'detached'`, `'killed'` — `:11046-11049`; `'killed'` set at `:3641`). Nothing classifies
`idle / in-tool-call / sleeping / parked / awaiting-join / terminal` as one taxonomy.

### 5.7 Loop → blockers

| Loop | Slice | Reads today | Would need | Blocker class |
|---|---|---|---|---|
| `send_query` `DISK:tools/workspace/worker_thread.py:3330` | 0.5 | own reply queue + caller TLS tokens | `machine_state(worker:name/iid/epoch)` | process boundary, latch multiplicity, scope vocabulary |
| `_await_reply_or_pause` `DISK:tools/workspace/worker_runtime_process.py:1114` | 0.1 | a `Future` + parent-local pause Event/dict | the child's mode + in-flight tool, from a frame or durable record | process boundary, no in-flight registry, latch multiplicity, scope vocabulary |
| `_action_join` `DISK:tools/workspace/worker_thread.py:11037` | 0.25 (literal) | job registry + inline status strings | mode taxonomy (awaiting-join vs in-tool) + scope key | scope vocabulary, mode taxonomy |
| `Sleep` `DISK:tools/sleep_tool.py:70` | 0.1 | TLS cancel/pause Event + `_external_stop` | publish its own mode (`sleeping`, `since`) into the same state | no in-flight registry, latch multiplicity, scope vocabulary, mode taxonomy |

### 5.8 Minimum new primitives, ordered

1. **A scope key type + `machine_state(scope)` reader** — new module + key constructor. ~1 new file,
   1–2 call sites. Nothing can be unified before a scope is expressible.
2. **An activity record with a mode enum** (`idle / in-tool-call(tool_name) / sleeping / parked /
   awaiting-join / terminal`) written by the tool loop and the park/kill/join paths. ~5–8 files:
   `agent/core` tool loop, `tools/workspace/worker_thread.py`, `tools/sleep_tool.py`,
   `tools/workspace/worker_runtime_process.py`.
3. **A cross-process carrier** — a `state` frame on the existing runtime protocol, or a per-workspace
   durable file (layout precedent `DISK:tools/workspace/worker_bodies.py:73-76`). ~2–4 files.
4. **Fold the four latches (§5.4) into readers of (2)** — `DISK:tools/cancellation.py`,
   `tools/sleep_tool.py`, `worker_runtime_process.py`, `worker_thread.py`. ~4–6 files.
5. **Rewrite the four loops against (2)** and give `_action_join`'s `0.25` a named constant. 4 files.

Steps 1–3 are the real work; 4–5 are mechanical once a state exists. **Ordering is load-bearing: doing
4 or 5 first just adds a fifth latch to reconcile later.**

---

## The one thing to fix first

Ordered by the operator's own priority: security, then features, then worker lifecycle, then
MCP/credentials.

### S1 — Pass the session to `_stop_worker_instance` (Stop and Kill)
- **What**: add the session argument at both call sites so the in-memory fast path filters like pause
  does.
- **Where**: `DISK:web_ui/backend/workspace_routes.py:1618` (stop) and `:1661` (kill); the guard it
  feeds is `:1448`; the correct pattern to copy is the pause call at `:2001-2005`.
- **Blast radius**: 1 file, 2 call sites. One-argument fix [ORCH-VERIFIED].
- **How you know it is fixed**: two workspaces, one same-named worker each (`architect` is a common
  name, so this is the normal case). Press **Kill** in workspace A. B's worker must still be alive;
  A's must be gone. That failing case is the one to re-execute. (Source-read today; the live press
  was not run — container stopped.)

### S2 — Make cross-workspace worker identity unrepresentable
- **What**: add a workspace dimension to the registry key so no caller *can* match another
  workspace's row, instead of relying on every caller remembering to filter.
- **Where**: `DISK:tools/workspace/worker_registry.py:196-198` (key is
  `(session_id, worker_name, instance_id)`); dependent call sites include
  `DISK:tools/workspace/pause_delivery.py:142-196` and the fast path at
  `DISK:web_ui/backend/workspace_routes.py:1448`.
- **Blast radius**: 1 registry file plus every registry reader — the Q2/Q3/Q4 readers all touch this
  key, so budget ~4–8 files.
- **How you know it is fixed**: S1's failing case must become *impossible to write* — a call site that
  omits the session fails to compile/typecheck or raises on lookup, rather than silently matching
  everything.

### S3 — Close the second host-execution door, or fence it
- **What**: either port `mcp_client.start()` onto `host_run` (requires `host_run_async` to become real
  code) or refuse to spawn a stdio MCP child until it can be gated. Right now the port's own docstring
  claim is false.
- **Where**: `DISK:tools/mcp_client.py` `start()` (`subprocess.Popen`); gate is
  `DISK:thoughtmachine/host_port.py:1-9`; the pinning test is
  `DISK:tests/test_mcp_client_uses_host_port.py`.
- **Blast radius**: 2–3 files + the pinning test's expectation.
- **How you know it is fixed**: the pinning test's deferral assertion is gone and replaced with an
  assertion that the spawn goes through `host_run`; grep for `subprocess.Popen` outside `host_port.py`
  returns nothing (or returns only a documented, approved exception with its own test).

### More security, smaller
- **Un-park the no-wrapping guard**: `DISK:.thoughtmachine/working_docs/tool_no_wrapping_guard.py:1-84`
  — 13 violations, 3 of 4 tests would fail; activating it and landing green belong in one PR.
  Blast radius: 1 guard file moved into `tests/` + the violating tool modules.
- **Give the credential boundary a boundary**: the live key sits in `tool_args['agent_config']['api_key']`
  (`DISK:agent/core/tool_executor.py:954`) with no redaction helper in `security/` (zero hits). A
  scrub at the result/log boundary is the missing piece; **NOT MEASURED** whether an echo path exists
  today, so this is hardening, not an incident.

### Features (Q3)
- **F1 — Put `token_limit`, `provider`, `model` in the definition.** Today the definition cannot
  express them (`DISK:agent/models/worker_definition.py:16-103`) and the derived thresholds claim to be
  derived from a field that does not exist (`:85-103`). Read them in `_build_agent_config` beside
  temperature (`DISK:tools/workspace/worker_thread.py:5083`). Blast radius: 2–3 files (+ the PATCH
  route already accepts unknown keys silently — the validation drop is the failure mode to test).
- **F2 — Make an instance editable.** The gate that must change is the single
  `if self._agent is None:` at `DISK:tools/workspace/worker_thread.py:6292-6293`; add an
  instance-override layer and a rebuild path under a lock, or an explicit `reconfigure` verb.
  Blast radius: 3–5 files. **How you know**: change a live worker's max_turns and see it take effect
  without a respawn.

### Worker lifecycle (Q5)
- **L1 — scope key + `machine_state(scope)` reader** (~1 file), then **L2 — activity record + mode
  enum** (~5–8 files), then **L3 — a carrier** (frame or per-workspace file, ~2–4 files). Only then
  fold the four latches and rewrite the four loops. **How you know**: a supervisor can answer "what is
  worker X doing right now" from one call while X is inside a tool call, and a pause issued while X is
  in `Sleep` lands within one slice without a fifth latch existing.

---

## Claims by instrument

| Instrument | Claims |
|---|---|
| **[ORCH-VERIFIED]** | F4 is real and is Stop **and** Kill (`DISK:web_ui/backend/workspace_routes.py:1618`, `:1661`, guard `:1448`, file fence `:1400-1426`, pause contrast `:2001-2005`); F4 is structural (`DISK:tools/workspace/worker_registry.py:196-198`); the second host-execution path exists and is knowing (`DISK:tools/mcp_client.py` `start()`, pinned by `DISK:tests/test_mcp_client_uses_host_port.py`); `host_bash` is gated not unregistered (`DISK:tools/host_bash_tool.py:89`, trap at `:79-88` vs `DISK:security/security_gate.py:1483-1485`); the payload mirror is verified absent at `17d6ac57`, merged at `d7c88b80`, and the comparison is **UNRUN** (needs `dump_payload` true + a restart), so the check is open, not blocked; running backend `0b041e95` vs HEAD `17d6ac57`, exec container stopped |
| **[READER-MEASURED]** (a worker read the file at this tree) | all Q1 display claims; Q2 pause/stop/kill/resume route tables and receipt vocabulary; all Q3 definition-vs-instance claims; Q4 chokepoints, guard census, invocation-time gate, credential injection sites, kill-switch verb and reaper; all Q5 loop line numbers, slice constants, `ExecutionState`, `runtime_dispatch_handle`, latch sites, scope-label absence |
| **[NOT MEASURED]** | live UI behaviour; anything requiring test execution (container stopped); **the live pause test**; payload dump / restart replay (merge landed at `d7c88b80`; **UNRUN** — needs `dump_payload` true + a server restart); Q1 §5 dedup of the doubled status line; Q2 §3 resume guards and §4–§5 dead-state vocabulary and three result envelopes; Q3 §2 the provider/LLM constructor site; Q4 §1 docker-socket and build/install tools, MCP grain, git-tool host path end-to-end; Q4 §3 key-in-log/result paths, vault store write-only property, PR #604; Q4 §4 survivors enumeration; Q4 §3 paginate-ticket residuals at this rev; Q5 whether a `state` frame already exists on the runtime protocol |

**Reader/orchestrator disagreements**: none material. The Q2 reader put the vacuous guard at
`:1452-1454` and the match/kill loop at `:1463-1469`; the orchestrator's read puts the guard at `:1448`
with the same semantics. The verdict stands; the finding is identical. The Q1 reader independently
measured the payload-dump absence that the orchestrator confirmed as merge-blocked, and drew a weaker
conclusion ("impossible without adding the dump") than the correct one (open, not blocked: the merge landed at `d7c88b80` and the check is still UNRUN).

## Post-commit correction (same night)

- **Corrected:** the tree statement (now `dev @ 266bdb38`, the commit this document lives in, composed at `17d6ac57`) and the payload-mirror rows — no longer *blocked on a merge*: the module exists on `dev`, and the UI-vs-payload comparison is **UNRUN** because it needs `provider_config['dump_payload']` true (RESTART_REQUIRED, defaults false) plus a server restart.
- **Root for the merge:** `d7c88b80` — "Merge pull request #608 from use-less-vars/feat/w5-payload-dump", at 03:06; `6f276043` is now an ancestor of `266bdb38`, and this document was committed at 03:14.
- A document's measurements age: this merge landed *before* the commit that published the document, which is exactly why a doc must carry the revision it was **measured** at and not the revision it was **committed** at.

