# Spec — the active-workers payload (what the Workers panel is allowed to claim)

Status: **design only. No code in this document, no code changed by it.**
Surface: `GET /api/workspace/{ws_id}/workers/active` → `_worker_active_entry()` → `WorkerManagementPanel.jsx`.
Out of scope here: pause *semantics* (that is the pause lane, D8), the workers *definition* CRUD, container lifecycle.

**Line-number convention.** Every `WorkerManagementPanel.jsx` line reference in this document is
to the MAIN checkout, `web_ui/frontend/src/components/WorkerManagementPanel.jsx` (2047 lines) — not to
the copy in this worktree, which carries the worker-hierarchy change and is 2210 lines. The two copies
have drifted: the worktree copy sits at +37 through roughly line 1245 and at +110 from roughly line
1538 onward, so a single flat offset does not apply — check a citation against the main tree, not
against the file in this worktree.

Every line reference below was read from the live tree at the time of writing:
`web_ui/backend/workspace_routes.py`, `tools/workspace/worker_thread.py`,
`tools/workspace/worker_registry.py`, `web_ui/frontend/src/components/WorkerManagementPanel.jsx`,
`web_ui/frontend/src/components/SessionSidebar.jsx`, `tests/test_active_workers.py`.

---

## 1. THE CLAIM

> **Claim (operator voice):** *"The Workers panel tells me which worker instances are actually
> running right now, what each one is doing, and how much work is queued behind it — and when it
> says a worker is stopped, the backend agrees."*

**Provenance.** The canonical wording belongs to the operator brief for this lane; it is
reproduced above and every downstream obligation depends only on its four assertions:

1. the list is **instances**, not configured templates;
2. for each instance it says **what it is doing now**;
3. it says **how much work is queued** behind it;
4. a status the panel shows is **asserted by the backend**, not by the panel.

If the operator's exact sentence differs, only this block changes — sections 2–8 are written
against assertions 1–4, not against the prose.

### 1.1 Why the payload makes the claim false today

**(A) "what each one is doing" — the payload carries no doing.**
`_worker_active_entry()` (`workspace_routes.py:779-802`) emits exactly ten keys and not one of
them answers *what*. The panel already normalises the fields it would need
(`current_task` `:851`, `current_context_tokens` `:845`, `max_context_tokens` `:846`) and already
renders them (`:1884-1911`, `:1780-1788`), so today those renders are dead branches fed by
`undefined`. What the row actually shows is a status word plus a queue count — a state machine,
not an answer to "doing what".

**(B) "how much work is queued" — the payload is honest; the panel is not.**
`_worker_queued_queries()` (`:735-776`) reports a real count and the real FIFO ids, read from
`WorkerThread.pending_query_jobs()`. The fabrication has exactly two sites: the single-worker kill
(`handleKill`, `WorkerManagementPanel.jsx:1107`) and the apply-then-kill respawn (`handleForceRespawn`,
`:1208`), each writing `queued_query_count: 0` and `queued_query_ids: []` into the local row. Bulk
stop-all does **not** do this: `handleStopAll` (`:1013`) only rewrites the status word to `'detached'`
and leaves both queued fields untouched.
The panel can therefore print "none queued" for a row whose backend state it never read —
claim 3 fails on the client side, not in the payload.

**(C) "which instances are actually running" — instances, yes; described, no.**
The payload is genuinely per-instance (`:779-802` reads the live thread, `:884` sorts by
`(worker_name, instance_id)`), so assertion 1 holds. Two of the row's slots read `None` on the wire,
but for different reasons. `last_heartbeat` is **not** hard-coded: it is
`getattr(thread, "last_heartbeat", None)` (`:794`) over a field that has a real producer
— `worker_thread.py:3026` declares `self.last_heartbeat: Optional[str] = None` and it is set at
`:5799`, `:6259`, `:6500`, `:6819` and `:6963` — so on a live thread it resolves to a real ISO
timestamp and the route passes it through (`tests/test_active_workers.py:126`). `container_id` *is*
de-facto always `None`: it is `getattr(thread, "container_id", None)` (`:793`), `WorkerThread` has no
`container_id` attribute at all (`grep 'self.container_id'` returns nothing), so the `getattr`
default always wins and the docstring at `workspace_routes.py:783-786` advertising "`container_id` is
the thread's provisioned container when attributable" documents something nothing implements. Three
further slots are normalised from keys that never arrive: `description` (`:842` → renders
blank-then-`—` at `:1524`), `tools` (`:843` → `{toolsList.length}` at `:1538`) and
`permission_footprint` (`:844`). The tools column does not render "unknown"; it renders the integer
**0**. A missing field is rendered as a measurement.

**(D) "when it says a worker is stopped, the backend agrees" — false, twice.**
First, `handleStop` writes `runtime_status: 'detached'` into the row on the strength of the POST
response alone (`:971`); no read-back is required, and the following poll silently overwrites it.
Second, `/workers/active` reports `thread.status` raw (`:790`), while the other front door for the
same object — `_list_entry_for()` (`worker_thread.py:1116-1178`) — *overrides* the value it reports
to `'failed'` or `'orphaned'`. Two surfaces describe the same worker with two different status
words, and a third (the panel) invents a fourth. Also, `elapsed` (`:709-731`) is an age with **no
sample time attached**, so the number is unfalsifiable at paint time: the reader cannot tell
whether 40s is 40s old or 40s fresh.

---

## 2. THE CHOKEPOINT

**One builder. `_worker_active_entry(thread)` at `workspace_routes.py:779-802`. Nothing else.**

The route (`:888-912`) is a wrapper: `_collect_active_workers(ws_id)` (`:804-885`), an optional
`session_id` filter (`:910-911`), `return entries` (`:912`). The sort happens inside the collector
immediately before it returns (`:884`: `entries.sort(key=lambda e: (e["worker_name"], e["instance_id"]))`).
So a row has exactly one birthplace, and every field the panel renders must be born there, read
from the live `WorkerThread`.

**Forbidden, explicitly:**

- a second endpoint (`.../workers/active-v2`, `.../workers/{name}/detail`, per-instance routes);
- a second `fetch` in the panel to fill row gaps;
- merging rows from `GET /workers` (`workspace_routes.py:648`, configuration only — docstring
  `:654-660`) or from `status.json` (`worker_thread.py:7675-7755`) into the rendered row;
- any client-side computation of a value the payload could state (ages, labels, counts).

**The one tolerated join.** The panel's definitions fetch (`WorkerManagementPanel.jsx:923-945`,
`GET /api/workspace/{ws}/workers`, `setDefinitions(map)` at `:941`) stays, for three reasons stated
in its own comment (`:915-921`): a *definition* is not *instance state*; the map is stored as
`null` ("not read yet") and is a distinct state from `{}`; and it is consumed only by the
button/respawn plan (`:1462-1466`), never to fill a runtime cell. It is tolerated, not blessed —
if a runtime cell ever needs a value that only the definition holds, that value must be copied onto
the thread at spawn and emitted by `_worker_active_entry()` (see group (b): `description`, `tools`,
`permission_footprint` are exactly this case, and the spawn already holds them on
`self.definition`, `worker_thread.py:2882`).

**One payload, one status word.** `/workers/active` must report the status the rest of the backend
reports for that worker. Where `_list_entry_for()` derives a status (`'failed'` when
`alive is False` with a `process_start_error`, `'orphaned'` when `_dispatch_expired_at` is set —
`worker_thread.py:1116-1178`), `/workers/active` must agree or state why it does not. (The
orphaned derivation is demoted to group (c) below; the `failed` one is a status-agreement
obligation and belongs to this spec's status contract.)

---

## 3. FIELD CONTRACT

Group **(a)** = emitted today by `_worker_active_entry()`, keep as-is (contract only).
Group **(b)** = needed by the claim and **a real producer already exists** — add here, in the
first PR.
Group **(c)** = needed by the claim and **no producer exists** — named, and deliberately not
invented by this payload.

Per-instance keys after the first PR: **22** (10 from (a) + 12 from (b)).
Envelope keys after the first PR: **3** (`payload_version`, `sampled_at`, `instances`) — see §5.

### (a) Emitted today — 10 rows

| field | type | nullable / absence | backend source of truth | consumed at | first PR? |
|---|---|---|---|---|---|
| `worker_name` | string | never null (getattr default `""`) | `WorkerThread.worker_name` (spawn attribute) | `WorkerManagementPanel.jsx:833` | yes — contract unchanged |
| `name` | string | never null — duplicate of `worker_name` | same attribute | `:833` (`e.worker_name ?? e.name ?? ''`), `:1451` | yes — kept for compatibility; documented duplicate |
| `instance_id` | int | never null (default `1`) | `thread.instance_id` | `:835`; identity key `workerInstanceKey` `:196` | yes |
| `status` | string | never null (default `"unknown"`) | `thread.status` (`:790`) | `:836` → `runtime_status`; `statusLabel` `:1559`; `SessionSidebar.jsx:130` | yes — value set must agree with §2 |
| `elapsed` | float \| null | null when `started_at` missing/unparseable; negative clamped to 0; 1 d.p. | `thread.started_at` via `_worker_elapsed_seconds()` `:709-731` (set `worker_thread.py:6262`) | `:1563-1572` | yes — but only valid with `sampled_at` (§4) |
| `session_id` | string | never null (default `""`) | `thread.session_id`; used as the route filter `:910-911` | `:837` | yes |
| `last_heartbeat` | string \| null (ISO-8601) | **not** a constant: `getattr(thread, "last_heartbeat", None)` (`:794`); null only when the thread has never beaten | `WorkerThread.last_heartbeat` — declared `worker_thread.py:3026`, set `:5799`, `:6259`, `:6500`, `:6819`, `:6963` | `:838`; fallback `:1789-1801` | yes — contract unchanged; absence semantics specified in (b) |
| `container_id` | — | **de-facto constant `null`**: `getattr(thread, "container_id", None)` (`:793`) over an attribute that does not exist, so the default always wins | none — `WorkerThread` has no `container_id` attribute (`grep 'self.container_id'` returns nothing); the docstring at `workspace_routes.py:783-786` is unimplemented | `:839` | yes — stays present-and-null; this is a legitimate "this build cannot report it" (see §5) |
| `queued_query_count` | int | never null (`0` fallback) | `WorkerThread.pending_query_jobs()` via `_worker_queued_queries()` `:735-776` | `:848`; `queuedQueryCount` `:270-280` | yes |
| `queued_query_ids` | list[str] | never null (`[]` fallback) | same deque, copied under `_queued_lock` | `:849`; `queuedQueryIds` `:267-273` | yes |

Notes that belong to the contract, not to taste:

- `queued_query_ids` is *ordered* and the order is the dispatch order (FIFO); a consumer may
  render it but may not re-sort it. This ordering is already pinned by
  `tests/test_active_workers.py:231`.
- The comment at `:267-273` citing `workspace_routes.py:585/:534` for the queue helpers is stale;
  the builder is `:735-776`. Correct the comment in the same PR that touches the panel.

### (b) Needed, producer already exists — 14 rows (12 per instance, 2 envelope)

| field | type | nullable / absence | backend source of truth (file:line) | consumed at | first PR? |
|---|---|---|---|---|---|
| `instance_label` | string | never null — bare `name` for id `None`/`1`, else `name#N` | `WorkerThread.instance_label` property `worker_thread.py:3232-3235` → `_WorkerRegistry.instance_label()` `worker_registry.py:355-366` | `WorkerManagementPanel.jsx:834`, `:1452` (`dispLabel`); current-task bar `:1884-1911` | yes |
| `description` | string \| null | null = the definition has none; **never `""`** to mean unknown | spawn definition `self.definition = definition` `worker_thread.py:2882`; field on `WorkerDefinition` `agent/models/worker_definition.py:16-46` | `:842`, `:1522-1524` | yes |
| `tools` | list[str] | never null; `[]` is a *measured* empty (the definition really declares none) | `self.definition.get("tools", [])` `worker_thread.py:5388` (also `:5291`) | `:843`, `:1449`, `:1538` | yes |
| `permission_footprint` | object | never null; `{}` is measured empty | `self._permission_footprint` `worker_thread.py:2938-2940` (`_canonicalize_worker_footprint`) | `:844`, `:1454`, permission bar block | yes |
| `current_task` | string \| null | null = idle (a real observation, cleared on completion) | `thread.current_task` — init `:3024`, set `:5562` (`query[:200]`), cleared `:4605`, `:6111`, `:6818`, `:6962` | `:851`, `:1884-1911` | yes |
| `current_context_tokens` | int \| null | **null when unknown** — the trailing `else 0` in `get_current_context_tokens()` (`:3253-3272`) must be removed, or this row is a fabricated zero | `_cached_context_tokens` (`:3078`) / state bridge, via `:3253-3272` | `:845`, `:1780-1788` | yes |
| `max_context_tokens` | int \| null | null when unknown, never a guessed limit | property `worker_thread.py:3238-3251` (`token_limit`, falsy → `None`) | `:846`, `:1783` | yes |
| `paused_manually` | bool | never null | `self._manual_only_pause` (`:3173` init `False`); payload shape already written at `:7694`; latch helpers `:1609`, `:1639`, `:1723`, `:4651` | `:847`, badge `:1762-1778` | yes |
| `last_heartbeat` | string \| null (ISO-8601) | null only if the worker never beat once — never a placeholder, never a `None` hard-code | real producer: `WorkerThread.last_heartbeat` — declared `worker_thread.py:3026`, set `:5799`, `:6259`, `:6500`, `:6819`, `:6963`; also persisted by `_write_status_file()` `:7687` (`:7675-7755`) | `:838`; replaces the `relativeTime(last_heartbeat)` fallback `:1789-1801` | yes — the producer exists; the obligation here is the absence contract, not a new producer |
| `last_query_at` | string \| null (ISO-8601) | null = no query has ever run on this instance | `thread.last_query_at` — init `:3033`, set `:6607`, reset `:4607` | new; truth behind `time_since_last_query` | yes |
| `time_since_last_query` | float \| null | null when `last_query_at` is null — **never replaced by a heartbeat age** | derived in the builder from `last_query_at` against `sampled_at` (§4) | `:850`, `:1789-1801` | yes — and the heartbeat fallback at `:1789-1801` is deleted, not kept |
| `error` | string \| null | null = no error recorded (cleared on successful turn) | `thread.error` — `_write_status_file` `:7690`, `_list_entry_for` `:1141` | not rendered today | payload yes / render **no** (named for the closure gap; rendering is a later receipt) |
| `payload_version` *(envelope)* | int | never null | the route, `workspace_routes.py:888-912` | the panel's normaliser, `:833-854` | yes — §5 |
| `sampled_at` *(envelope)* | string (ISO-8601, UTC offset) | never null | the route, sampled once per call | staleness display + all server-derived ages | yes — §4 |

### (c) Needed, no producer — 4 rows — **out of scope for the first PR**

| field | why the claim wants it | why it is not in this payload |
|---|---|---|
| in-flight dispatch id + dispatch state (`queued` / `dispatched` / `running`, with `query_id`) | distinguishes "waiting behind N" from "actually being worked on" — the sharpest form of claim 2 | `pending_query_jobs()` returns ids with **no state field**; `_record_dispatch_expiry()` (`worker_thread.py:~1060-1114`) records only *expiry*. Emitting a state here would mean the payload inventing the state machine. Requires a producer change in the dispatch path, owned elsewhere. |
| job terminality (per-query outcome: completed / failed / cancelled) | "queued behind it" is only half the truth; the operator's next question is what happened to the ones that left the queue | nothing in the thread records a per-job outcome. No producer, no field. |
| dispatch expiry / `orphaned` (design `docs/DESIGN_WORKERS.md:103` "W8 — Expiry is an event, not an absence", `:253` S1) | a wedged worker must not read as merely idle | The data exists on the thread (`_dispatch_expired_at`, `_dispatch_expired_query_id`) and is already *derived into a status* by `_list_entry_for()` (`:1116-1178`), but only through the `action="list"` envelope — never through `thread.status`. Promoting `'orphaned'` into `/workers/active` is a status-vocabulary change across surfaces (see §2) and is not specified here. `DESIGN_WORKERS.md:276` records that these fields did not exist at that revision; they do now, which is why this is a *scheduling* demotion, not a *capability* gap. |
| definition `source` (which definition revision / file an instance was spawned from) | "is this row running the definition I just edited?" | `self.definition` holds the dict only — no revision, hash or mtime. No producer. |

**No field from (a) is demoted.** Two of them read `None` today for different reasons:
`last_heartbeat` is promoted to (b) because it has a real producer (`worker_thread.py:3026`, set
`:5799`, `:6259`, `:6500`, `:6819`, `:6963`) and must keep a stated absence contract, while
`container_id` stays in
(a) as a documented present-and-null (§5).

---

## 4. STALENESS CONTRACT

The payload names its own sampling instant, and **no age is computed anywhere else**.

- **`sampled_at`** — ISO-8601 with UTC offset, produced **once per request** by
  `get_active_workers()` (`workspace_routes.py:888-912`) *before* the rows are assembled, and
  carried in the envelope. Same format as the timestamps the thread already writes
  (`worker_thread.py:6262`).
- **Server-derived ages.** `elapsed` and `time_since_last_query` are computed in the builder
  against `sampled_at`, so every row in one response is aged against one instant. A row may not
  be aged against `time.time()` at render, and the panel may not compute `Date.now() - new Date(ts)`
  for a value the payload states — `relativeTime()` (`:153-163`) therefore stops being applied to
  `last_heartbeat`/`time_since_last_query` (`:1789-1801`).
- **Client-derived, and only this.** The panel may compute **one** age: how old the sample is,
  `now - sampled_at`, rendered as "as of 2s ago" next to the list (a free function over the envelope,
  never per row). This is the only place the client's clock is legitimate, because it is the only
  quantity the client actually knows.
- **Ticking.** `formatDuration(w.elapsed)` (`:1563-1572`) is static text between polls, which is
  correct under this contract: it is an age *at sample time*, and the neighbouring "as of" tells the
  reader how stale the sample is. A ticking counter would be a client-side fabrication of a value
  nobody measured.

**Residual (accepted, stated, not fixed here).** Between the sample and the paint there is one
poll interval (3s, `:867-869`) plus render; between a thread mutation and the sample there is up to
one poll interval. The payload is never fresher than the poll, and it does not claim to be. Second
residual: the entry is assembled field-by-field from a mutating thread object with no snapshot
lock, so a single response can contain fields from two adjacent moments (e.g. `current_task` from
before a clear and `status` from after it). Under this contract that is legal — it is why the ages
are tied to `sampled_at` rather than implying atomicity.

---

## 5. VERSIONING AND HONEST ABSENCE

### 5.1 Shape

The endpoint returns a bare JSON array today (`:912`). The first PR changes it to an envelope:

```
{
  "payload_version": 1,
  "sampled_at": "2025-01-01T00:00:00+00:00",
  "instances": [ { ...22 keys... }, ... ]
}
```

**This is a breaking shape change, and it is the only one.** There is no existing version-key
convention anywhere in `web_ui/backend` (no `schema_version` / `payload_version` / `api_version`
hits), so `payload_version` is new here and must be specified, not inherited. Consumers that must
change in the same PR, or they silently render nothing:

- `WorkerManagementPanel.jsx:823` (normaliser `:833-854` — `Array.isArray(json) ? json : []` would
  become `[]`);
- `SessionSidebar.jsx:130`;
- the fixtures that feed them: `WorkerManagementPanelActiveInstances.test.jsx:52`,
  `WorkerManagementPanelQueueAndTermination.test.jsx:51`,
  `WorkerManagementPanel.loadError.test.jsx:52`, `SessionSidebar.test.jsx:152/:280/:628/:651/:662`;
- `web_ui/frontend/dist/**` is a build artefact — rebuilt, never hand-edited.

### 5.2 Rules

1. **Present-or-null, never omitted.** Every field in §3 is always present. Absence is expressed as
   `null`, never by dropping a key. A consumer can therefore distinguish "the backend says unknown"
   (`null`) from "this backend is too old to know the field" (key missing).
2. **`payload_version` is an integer and additive changes do not bump it.** Adding a field, or
   filling in a field that was `null`-forever, is not a breaking change. Removing a field, changing
   a type, or changing the meaning of a value bumps it. Today's value is `1`.
3. **The panel renders the distinction, in words.** `null` renders as `—` (unknown to a backend that
   is current: e.g. `container_id`, or `current_context_tokens` when the state bridge has no count).
   A **missing key** on a newer-shaped payload renders as *"this build cannot report X"* — never as
   `—`, and never as a number. This is the rule that the tools column violates today:
   `{toolsList.length}` (`:1538`) prints `0` for an absent field, converting absence into a
   measurement. `0 tools` is only allowed to appear when the payload says `tools: []`.
4. **`last_heartbeat`'s heartbeat fallback is deleted, not repaired.** `:1789-1801` currently
   renders a heartbeat age under the title "Time since last query". Once
   `time_since_last_query` has a real producer (§3 (b)) that substitution is a semantic lie in both
   directions, and the block renders `—` when the field is `null`.

---

## 6. THE OPTIMISTIC-WRITE VIOLATION

### 6.1 What happens now

`handleStop` (`WorkerManagementPanel.jsx:920-1000`) posts to
`/workers/{name}/stop`, and on a 2xx — with no read-back — writes
`{ ...w, runtime_status: 'detached' }` into the rendered row (`:971`). The comment at that line
cites `worker_thread.py:1494` to justify the word, i.e. the *client* is asserting what the
*backend* will have decided. The same pattern runs in five more places: `'detached'` for
stop-all (`:1013`), `'pausing'` (`:1042`), `'ready'` (`:1075`), and `'killed'` plus a fabricated
`queued_query_count: 0` / `queued_query_ids: []` for kill (`:1107`, `:1208`).

Failure modes, all real and none hypothetical:

- **Flip-flop.** If the stop is accepted but the thread is still finishing work, the next poll
  (`:867-869`) returns the true status and the row jumps `detached → busy` beneath the operator.
- **Wrong affordances.** `'detached'` renders a **Resume** button and removes **Stop**
  (the status cell, `:1559` onward) on the strength of a local write; the operator can be offered a recoverable
  revival for a worker the backend has already killed.
- **Fabricated measurement.** `queued_query_count: 0` is a *number* the panel never read. Under
  §5.3 that is worse than `—`.
- **Claim 4 is false by construction.** "When it says a worker is stopped, the backend agrees" —
  the panel says it before asking.

### 6.2 Required shape

- `/workers/active` is a **read-only view**. The row a payload produced is **immutable** until the
  next payload; no handler may assign to `status`, `runtime_status`, `queued_query_count`,
  `queued_query_ids`, or any other contract field.
- Per-row UI state may carry **at most** `pending: { action }` — a client-side affordance — rendered
  as a disabled control reading "Stopping…"/"Killing…". It is not a status and must never be
  rendered in the status cell.
- A status changes **only** when a fetched payload asserts it. If the operator clicks Stop and the
  next payload still says `busy`, the row says `busy` — that is the feature, not a glitch: it is the
  backend reporting, and §5.3 governs how the operator reads it.
- Kill may not zero the queue locally. The queue cells show the last payload's values until a
  payload revises them.

### 6.3 The pinning test (specified, **not written here**)

A new frontend test, same harness as `WorkerManagementPanelQueueAndTermination.test.jsx`
(`ACTIVE_URL` `:51`), covering both writes:

1. Fixture: one row with `runtime_status: 'busy'`, `queued_query_count: 2`, two ids.
2. Click **Stop**; the POST resolves 200; the *next* `GET /workers/active` returns the row still
   `'busy'` (a backend that did not stop).
3. **Must fail today:** the row renders `detached` (or `Stopping` in the status cell) and the
   Resume control appears.
4. **Must pass after:** the row renders `busy`, `Stop` is still offered, and the only trace of the
   click is a disabled "Stopping…" affordance that clears when the payload settles.
5. Repeat with **Kill**: the response 200 and the follow-up payload still reporting
   `queued_query_count: 2` — the rendered queue must remain `2`, and the ids must not disappear.

---

## 7. RECEIPTS

Four receipts. Each names the mutation that must turn it **RED** — a receipt that cannot fail is
not a receipt.

### (a) Contract key-set

`tests/test_active_workers.py` already contains an exact-key-set receipt
(`:114`, `set(entry.keys()) == {...}`) — extend it, do not replace it: the envelope keys
(`payload_version`, `sampled_at`, `instances`) and the **22** per-instance keys, per row, for a row
in every state the suite already builds (`:79` instances-not-templates, `:168` session filter,
`:231` FIFO queue, `:250` empty queue, `:326` stopped/killed).
**Must go RED on:** adding, renaming, or dropping any key without updating the receipt; emitting a
key with a `None` placeholder where a producer is expected (e.g. re-hard-coding `last_heartbeat`).

### (b) Per-field render

One frontend test per group-(b) field: fixture supplies the field with a distinctive value, and the
assertion is on the rendered text/label at the cited line, not on the normalised object. Minimum set:
`instance_label` → row label (`:1452`); `description` → `:1524`; `tools` → count `:1538` **and** the
`title` join; `permission_footprint` → the permission bar; `current_task` → `:1884-1911`;
`current_context_tokens` / `max_context_tokens` → `:1780-1788`; `paused_manually` → badge
`:1762-1778`; `time_since_last_query` → `:1789-1801`.
**Must go RED on:** the field being renamed in the payload without the panel following, or the
normaliser's `?? default` swallowing the new key (a fixture value that never reaches the DOM).

### (c) No-fabrication

Three assertions that absence is never rendered as a measurement. (i) A payload with
`tools: null`/key-absent renders *"this build cannot report tools"*, never `0`; `tools: []` renders
`0`. (ii) A payload with `current_context_tokens: null` renders no ctx chip — not `0`, not `0 / N`.
(iii) A payload with `time_since_last_query: null` renders `—` under "Time since last query" and
does **not** fall back to a heartbeat age.
**Must go RED on:** reinstating any `?? 0` / `|| []` default in the normaliser (`:842-854`) or any
numeric or `relativeTime` fallback in the row.

### (d) Optimistic-write

The test in §6.3, plus a static one: no assignment to a contract field may appear in a handler —
`grep` for `runtime_status:` / `queued_query_count:` inside `WorkerManagementPanel.jsx` returns only
read sites.
**Must go RED on:** re-introducing any client-side status write (`:971`, `:1013`, `:1042`, `:1075`,
`:1107`, `:1208`) or a queue zeroing.

---

## 8. RESIDUALS

Named so that nobody discovers them as bugs later.

1. **Poll latency is the freshness floor.** 3s (`:867-869`) plus render; there is no websocket for
   worker state and this spec does not add one. §4 makes the staleness legible rather than smaller.
   A websocket push would supersede §4's model, not merely tighten it.
2. **Torn rows.** The entry is assembled from a mutating thread object without a snapshot lock
   (§4) — one response may mix two moments. Accepted; not fixed here.
3. **Pause surface is a different lane.** Whether "pausing" is a state the backend reports at all,
   and what a paused worker may still accept, is **D8**. This spec only fixes the *payload's* side:
   `paused_manually` is emitted from `_manual_only_pause` (`worker_thread.py:3173`) and nothing more.
   The panel's `'pausing'` write (`:1042`) is deleted under §6 regardless of what D8 decides.
4. **Multi-instance identity.** `instance_id` is assumed stable for the life of an instance. If the
   registry ever reuses an id after a kill, `workerInstanceKey` (`:196`, `` `${name}#${instance_id ?? '0'}` ``)
   collides and the panel merges two instances — the *order* guarantee (`:884`) survives, the
   *identity* one does not. No producer today guarantees non-reuse; if the registry starts reusing
   ids, the payload needs a spawn-generation field.
5. **Status vocabulary is split across surfaces.** `/workers/active` reports `thread.status`
   (`:790`) while `_list_entry_for()` derives `'failed'`/`'orphaned'` (`worker_thread.py:1116-1178`).
   This spec fixes only the `'failed'` half (agreement) and defers `'orphaned'` to group (c).
   The panel's `statusLabel` (`:1559`) degrades anything it does not know to
   `"<status> (unrecognized)"`, which is the honest behaviour to keep until the vocabulary is one.
6. **The panel's other client-side inference.** The `prevStatusMapRef` effect (`:790-815`) infers
   `ready`/`busy` *transitions* from successive payloads to auto-select a worker. That is inference
   over read-only data, so it is compatible with §6 — but it is an inference, and if the payload
   ever gains a "started a turn" event it should be replaced by it.
7. **Anything not grounded in a real producer is absent on purpose.** Group (c) is the complete list
   of what the claim wants and the backend cannot yet say. No field in this spec is a placeholder
   for a later idea: every (b) row names a file:line that already exists today.
